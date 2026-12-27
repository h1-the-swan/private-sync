"""Find the files of an Archive that are missing or different in a Project."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from private_sync.archive import SavedFile
from private_sync.archive_reader import Metadata
from private_sync.blob_contents import blob_checksums
from private_sync.checked_archive import CheckedArchive
from private_sync.git_settings import read_settings
from private_sync.git_status import GitError, check_checkout, run_git
from private_sync.project import Checkout, Project
from private_sync.restored_links import moved
from private_sync.saved_state import CONFIG, GIT_DIRECTORY

_BLOCK_SIZE = 1024 * 1024
_NANOSECONDS = 10**9
_SYMLINK = "120000"
_EXECUTABLE = "100755"


class Status(Enum):
    """How the file here compares with the one in the Archive."""

    MISSING = auto()
    NEWER_THERE = auto()
    NEWER_HERE = auto()
    SAME_TIME = auto()
    EXECUTABLE_THERE = auto()
    EXECUTABLE_HERE = auto()


@dataclass(frozen=True, slots=True)
class Difference:
    """A file of the Archive that isn't the same here. `path` is the one in the Archive.

    `there` and `here` are modification times. For a file here without uncommitted
    changes, `here` is the time of its last commit, or None if that is older than
    `there`.
    """

    path: str
    layer: str
    size: int
    status: Status
    there: int
    here: int | None = None


@dataclass
class FileComparison:
    """`absent` are the directories in the Archive of Checkouts that don't exist here,
    if they have files in it. `unreadable` maps paths here to the reason."""

    differences: list[Difference] = field(default_factory=list)
    absent: list[str] = field(default_factory=list)
    unreadable: dict[Path, str] = field(default_factory=dict)


def compare_files(archive: CheckedArchive, project: Project) -> FileComparison:
    """Compare the files of every Checkout in the Archive with the same one here.

    That is the main checkout, or the worktree with the same name in git. A file is the
    same if its content and executable bit are, or if git has it like that in the
    current commit here. Raises GitError if git can't read the config of the Project.
    """
    manifest = archive.manifest
    here = {checkout.worktree: checkout for checkout in project.checkouts}
    moves = {manifest.path: project.root}
    for saved in manifest.checkouts:
        if saved.path is not None and saved.worktree in here:
            moves[saved.path] = here[saved.worktree].path
    files: dict[str, dict[str, SavedFile]] = {}
    for path, file in manifest.files.items():
        parts = path.split("/", 2)
        directory = parts[0] if parts[0] == "main" else "/".join(parts[:2])
        files.setdefault(directory, {})[path.removeprefix(f"{directory}/")] = file

    result = FileComparison()
    compares_modes = _records_modes(archive, project)
    for saved in manifest.checkouts:
        if saved.directory not in files:
            continue
        checkout = here.get(saved.worktree)
        if checkout is None:
            result.absent.append(saved.directory)
        comparer = _CheckoutComparer(
            archive,
            saved.directory,
            files[saved.directory],
            checkout,
            moves,
            compares_modes=compares_modes,
            has_git=project.is_repository,
        )
        result.differences += comparer.run()
        result.unreadable |= comparer.unreadable
    result.differences.sort(key=lambda item: item.path)
    return result


def _records_modes(archive: CheckedArchive, project: Project) -> bool:
    """Whether the file systems on both sides have an executable bit, as git sees it."""
    config = archive.root / GIT_DIRECTORY / CONFIG
    if config.exists():
        for setting in read_settings(config, isolated=True):
            if setting.key == "core.filemode" and (setting.value or "").lower() in (
                "false", "no", "off", "0",
            ):  # fmt: skip
                return False
    if project.git_directory is None:
        return True
    options = ("--type=bool", "--default=true", "core.fileMode")
    return run_git(project.git_directory, "config", *options).strip() == "true"


@dataclass(frozen=True, slots=True)
class _Found:
    """A file or symlink here. `checksum` is None if the size says enough."""

    size: int
    is_executable: bool
    modified_ns: int
    target: str | None
    checksum: str | None


class _CheckoutComparer:
    def __init__(
        self,
        archive: CheckedArchive,
        directory: str,
        files: Mapping[str, SavedFile],
        checkout: Checkout | None,
        moves: Mapping[str, Path],
        *,
        compares_modes: bool,
        has_git: bool,
    ) -> None:
        self.unreadable: dict[Path, str] = {}
        self._metadata: Mapping[str, Metadata] = archive.unpacked.metadata
        self._layers = archive.manifest.file_layers
        self._directory = directory
        self._files = files
        self._root = checkout.path if checkout is not None else None
        self._moves = moves
        self._compares_modes = compares_modes
        self._has_git = has_git
        self._is_directory = {"": True}

    def run(self) -> Iterator[Difference]:
        if self._root is None:
            for path in self._files:
                yield self._difference(path, Status.MISSING)
            return
        different: dict[str, _Found | None] = {}
        for path, saved in self._files.items():
            try:
                found = self._look(self._root, path, saved.size)
            except OSError as exc:
                self.unreadable[self._root / path] = exc.strerror or str(exc)
                continue
            if found is None or not self._is_same(path, saved, found):
                different[path] = found
        yield from self._compare_with_git(self._root, different)

    def _look(self, root: Path, path: str, size: int) -> _Found | None:
        """What is here, with its checksum if it has this size. None if no file is.

        A file behind a symlink to another directory isn't part of the Checkout.
        """
        if not self._has_directory(root, path.rpartition("/")[0]):
            return None
        place = root / path
        try:
            info = os.lstat(place)
        except (FileNotFoundError, NotADirectoryError):
            return None
        is_executable = bool(info.st_mode & stat.S_IXUSR)
        if stat.S_ISLNK(info.st_mode):
            target = os.readlink(place)
            return _Found(info.st_size, False, info.st_mtime_ns, target, None)
        if not stat.S_ISREG(info.st_mode):
            return None
        checksum = _checksum(place) if info.st_size == size else None
        return _Found(info.st_size, is_executable, info.st_mtime_ns, None, checksum)

    def _has_directory(self, root: Path, path: str) -> bool:
        unknown = []
        while path not in self._is_directory:
            unknown.append(path)
            path = path.rpartition("/")[0]
        is_there = self._is_directory[path]
        for path in reversed(unknown):
            if is_there:
                try:
                    is_there = stat.S_ISDIR(os.lstat(root / path).st_mode)
                except (FileNotFoundError, NotADirectoryError):
                    is_there = False
            self._is_directory[path] = is_there
        return is_there

    def _is_same(self, path: str, saved: SavedFile, found: _Found) -> bool:
        return self._has_same_content(path, saved, found) and (
            found.is_executable == self._was_executable(path)
            or not self._compares_modes
            or saved.target is not None
        )

    def _has_same_content(self, path: str, saved: SavedFile, found: _Found) -> bool:
        if saved.target is None:
            return found.checksum is not None and found.checksum == saved.sha256
        return found.target is not None and (
            found.target == saved.target or found.target == self._new_target(path)
        )

    def _new_target(self, path: str) -> str | None:
        """Where an absolute symlink into the old Project would lead in this one."""
        target = self._files[path].target
        if target is None or not os.path.isabs(target):
            return None
        return moved(os.path.normpath(target), self._moves)

    def _was_executable(self, path: str) -> bool:
        metadata = self._metadata[f"{self._directory}/{path}"]
        return bool(metadata.mode & stat.S_IXUSR)

    def _compare_with_git(
        self, root: Path, different: Mapping[str, _Found | None]
    ) -> Iterator[Difference]:
        """Leave out what the current commit has, and find out which side is newer."""
        committed = self._committed(root) if different else {}
        wanted: dict[str, set[int]] = {}
        for path, found in different.items():
            if path in committed:
                sizes = wanted.setdefault(committed[path][1], set())
                sizes.add(self._files[path].size)
                if found is not None:
                    sizes.add(found.size)
        blobs = blob_checksums(root, wanted)
        unchanged = set()
        left: dict[str, _Found | None] = {}
        for path, found in different.items():
            mode, object_id = committed.get(path, ("", ""))
            blob = blobs.get(object_id)
            if blob is None:
                left[path] = found
                continue
            saved = self._files[path]
            there = _EXECUTABLE if self._was_executable(path) else "100644"
            if saved.target is not None:
                there = _SYMLINK
            is_same_kind = mode == there or (
                not self._compares_modes and _SYMLINK not in (mode, there)
            )
            if is_same_kind and blob == saved_content(saved):
                continue
            left[path] = found
            if found is not None and self._is_unchanged(root / path, found, blob, mode):
                unchanged.add(path)
        times = [self._time_there(path) for path in unchanged]
        commits = _commit_times(root, min(times)) if times else {}
        for path, found in left.items():
            yield self._describe(path, found, path in unchanged, commits)

    def _is_unchanged(
        self, place: Path, found: _Found, blob: tuple[int, str], mode: str
    ) -> bool:
        """Whether the file here is the one in the current commit."""
        size, checksum = blob
        if found.size != size or (found.target is not None) is not (mode == _SYMLINK):
            return False
        if found.target is not None:
            return _content_of_symlink(found.target) == blob
        try:
            return (found.checksum or _checksum(place)) == checksum
        except OSError:
            return False

    def _describe(
        self,
        path: str,
        found: _Found | None,
        is_unchanged: bool,
        commits: Mapping[str, int],
    ) -> Difference:
        if found is None:
            return self._difference(path, Status.MISSING)
        if self._has_same_content(path, self._files[path], found):
            is_there = self._was_executable(path)
            status = Status.EXECUTABLE_THERE if is_there else Status.EXECUTABLE_HERE
            return self._difference(path, status)
        there = self._time_there(path)
        # The file itself has the time at which git wrote it here.
        here = commits.get(path) if is_unchanged else found.modified_ns
        if here is not None and is_unchanged and here <= there:
            here = None
        if here is None or here < there:
            status = Status.NEWER_THERE
        else:
            status = Status.NEWER_HERE if here > there else Status.SAME_TIME
        return self._difference(path, status, here)

    def _time_there(self, path: str) -> int:
        return self._metadata[f"{self._directory}/{path}"].mtime_ns

    def _difference(
        self, path: str, status: Status, here: int | None = None
    ) -> Difference:
        name = f"{self._directory}/{path}"
        size, there = self._files[path].size, self._time_there(path)
        return Difference(name, self._layers[name], size, status, there, here)

    def _committed(self, root: Path) -> dict[str, tuple[str, str]]:
        """The mode and object id of each path in the current commit, if there is one.

        If git fails, more files count as different.
        """
        if not self._has_git:
            return {}
        try:
            check_checkout(root)
            tree = run_git(
                root, "--no-replace-objects", "ls-tree", "-r", "-z", "--full-tree",
                "HEAD",
            )  # fmt: skip
        except GitError:
            return {}
        committed = {}
        for record in filter(None, tree.split("\0")):
            details, _, path = record.partition("\t")
            mode, _, object_id = details.split(" ")
            committed[path] = (mode, object_id)
        return committed


def _commit_times(root: Path, since_ns: int) -> dict[str, int]:
    """When each path was last committed on the current branch, in nanoseconds.

    Has only the paths that were committed since a time.
    """
    try:
        output = run_git(
            root,
            "log",
            f"--max-age={max(0, since_ns // _NANOSECONDS)}",
            "--no-show-signature",
            "--no-color",
            "--no-renames",
            "--name-only",
            "-z",
            # No path in a repository starts with a slash.
            "--format=//%ct",
            "HEAD",
        )
    except GitError:  # As for a clone that lacks some of the history.
        return {}
    times: dict[str, int] = {}
    time, is_first = 0, False
    for item in output.split("\0"):
        if item.startswith("//"):
            time, is_first = int(item[2:]) * _NANOSECONDS, True
        elif item:
            path = item.removeprefix("\n") if is_first else item
            times[path] = max(time, times.get(path, 0))
            is_first = False
    return times


def _checksum(path: Path) -> str:
    # Something else, such as a pipe, may have taken the place of the file.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    checksum = hashlib.sha256()
    with open(os.open(path, flags), "rb") as file:
        while block := file.read(_BLOCK_SIZE):
            checksum.update(block)
    return checksum.hexdigest()


def saved_content(saved: SavedFile) -> tuple[int, str]:
    """The size and SHA-256 of a file, or of what git stores for a symlink."""
    if saved.target is not None:
        return _content_of_symlink(saved.target)
    assert saved.sha256 is not None
    return saved.size, saved.sha256


def content_here(root: Path, path: str) -> tuple[int, str] | None:
    """The same as `saved_content` for a path in a Checkout, or None if no file can be
    read there. One behind a symlink to another directory isn't in the Checkout."""
    place = root / path
    try:
        if os.path.realpath(place.parent) != str(place.parent):
            return None
        info = os.lstat(place)
        if stat.S_ISLNK(info.st_mode):
            return _content_of_symlink(os.readlink(place))
        if not stat.S_ISREG(info.st_mode):
            return None
        return info.st_size, _checksum(place)
    except OSError:
        return None


def _content_of_symlink(target: str) -> tuple[int, str]:
    content = os.fsencode(target)
    return len(content), hashlib.sha256(content).hexdigest()
