"""Restore the Project in an Archive into an empty directory."""

from __future__ import annotations

import os
import shutil
import stat
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from private_sync.archive_reader import (
    ArchiveError,
    UnpackedArchive,
    is_git_name,
    plain_name,
)
from private_sync.backup_record import checkout_directory
from private_sync.checked_archive import CheckedArchive, open_archive
from private_sync.damaged_repository import (
    DamagedRepository,
    rebuild_damaged,
    restore_index,
    set_leftovers_aside,
)
from private_sync.git_crypt import move_keys
from private_sync.git_history import INDEX
from private_sync.git_status import GitError, run_git
from private_sync.lfs_objects import restore_lfs_objects
from private_sync.manifest_reader import Manifest, SavedCheckout
from private_sync.paths import display_path
from private_sync.rebuild import BaseMissing, link_worktree, rebuild_repository
from private_sync.restored_links import RestoredLinks, restore_links
from private_sync.rules import RULES_FILE_NAME
from private_sync.saved_state import (
    GIT_COPY,
    GIT_DIRECTORY,
    STATE,
    WORKTREE_CONFIG,
    Operation,
    git_files_directory,
    operations,
)
from private_sync.state_restorer import (
    SetAside,
    TreeMissing,
    accept_filtered,
    check_out,
    restore_state_files,
    restore_worktree_settings,
    write_set_aside,
)

# Exists in the destination for as long as a restore isn't complete.
UNFINISHED = "restore-not-finished"

_MAX_NAMES = 5

# What git, or a tool that works with it, may read or run in a git directory.
_GIT_DIRECTORY_NAMES = frozenset(
    "annex branches commondir config config.worktree description git-crypt head hooks "
    "index info lfs logs modules objects packed-refs rebase-apply rebase-merge refs "
    "reftable remotes rr-cache sequencer shallow svn worktrees".split()
)


@dataclass
class Restoration:
    """A restored Project. `places` has the new path of each Checkout, by its directory
    in the Archive, and `root` that of the Project.

    `kept_refs` maps refs to the worktrees whose detached commits they hold, because
    those worktrees weren't restored. `kept_work` does so for staged content and what an
    operation in progress needs. `set_aside` is what isn't in effect, and `in_progress`
    is by the directory of a Checkout in the Archive. `problems` are what differs from
    the original in ways that a user has to know of. `base_missing` is why the history
    isn't restored, if it needs commits from a remote.
    """

    manifest: Manifest
    destination: Path
    root: Path
    places: dict[str, Path] = field(default_factory=dict)
    links: RestoredLinks = field(default_factory=RestoredLinks)
    kept_refs: dict[str, str] = field(default_factory=dict)
    kept_work: dict[str, str] = field(default_factory=dict)
    set_aside: SetAside = field(default_factory=SetAside)
    in_progress: dict[str, list[Operation]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    base_missing: BaseMissing | None = None

    @property
    def has_problems(self) -> bool:
        return bool(self.manifest.problems or self.problems or self.base_missing)


def restore_archive(
    archive: Path,
    destination: Path,
    private_key_file: Path | None,
    *,
    base: Path | None = None,
    before_finishing: Callable[[], None] = lambda: None,
) -> Restoration:
    """Rebuild a Project below `destination`, which must be empty or not exist yet.

    `base` is that of `rebuild_repository`.
    After a failure, `destination` is as it was before. `before_finishing` is called
    when everything is in its place. Raises ArchiveError or EncryptionError.
    """
    with restoring_into(destination, before_finishing) as new:
        checked = open_archive(archive, private_key_file, new.unfinished)
        return _Restorer(checked, new.destination, new.created, base).run()


@dataclass
class NewDirectory:
    """A destination that is being filled. `unfinished` is an empty private directory in
    it, and `created` lists everything else that is to be removed after a failure."""

    destination: Path
    unfinished: Path
    created: list[Path] = field(default_factory=list)


@contextmanager
def restoring_into(
    destination: Path, before_finishing: Callable[[], None]
) -> Iterator[NewDirectory]:
    """Leave `destination` as it was before if anything fails.

    Raises ArchiveError unless it is empty or can be created, and in place of a GitError
    or OSError.
    """
    was_created = _prepare(destination)
    destination = destination.resolve()
    new = NewDirectory(destination, destination / UNFINISHED)
    try:
        new.unfinished.mkdir(mode=0o700)
        yield new
        before_finishing()
        shutil.rmtree(new.unfinished)
    except BaseException as exc:
        for path in new.created:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                with suppress(OSError):
                    path.unlink(missing_ok=True)
        if not any(map(os.path.lexists, new.created)):
            shutil.rmtree(new.unfinished, ignore_errors=True)
        if was_created:
            with suppress(OSError):
                destination.rmdir()
        if isinstance(exc, GitError):
            message = f"the git repository can't be rebuilt: {exc}"
            raise ArchiveError(message) from exc
        if isinstance(exc, OSError):
            where = display_path(str(destination))
            raise ArchiveError(f"can't restore into {where}: {exc}") from exc
        raise


def _prepare(destination: Path) -> bool:
    """Make sure of an empty directory, and return whether it had to be created."""
    where = display_path(str(destination))
    try:
        destination.mkdir()
        return True
    except FileNotFoundError as exc:
        raise ArchiveError(
            f"can't create {where}, because the directory above it doesn't exist"
        ) from exc
    except FileExistsError:
        pass
    except OSError as exc:
        raise ArchiveError(f"can't create {where}: {exc.strerror}") from exc
    try:
        with os.scandir(destination) as entries:
            if next(entries, None) is None:
                return False
    except OSError as exc:
        raise ArchiveError(f"can't use {where}: {exc.strerror}") from exc
    raise ArchiveError(f"{where} isn't empty. Name a new or an empty directory")


class _Restorer:
    def __init__(
        self,
        archive: CheckedArchive,
        destination: Path,
        created: list[Path],
        base: Path | None,
    ) -> None:
        self._base = base
        self._archive = archive
        self._manifest = archive.manifest
        self._destination = destination
        self._created = created
        self._taken = {_folded(UNFINISHED)}
        root = self._new_sibling([self._manifest.name])
        self._result = Restoration(self._manifest, destination, root)
        # Where directories of the Project were, and are now.
        self._moves = {self._manifest.path: root}
        self._git_directory: Path | None = None
        # In place of `git` in the manifest, if git couldn't use the repository.
        self._damaged: DamagedRepository | None = None

    def run(self) -> Restoration:
        manifest, result = self._manifest, self._result
        included = [item for item in manifest.checkouts if item.is_included]
        if manifest.includes_history:
            self._restore_repository()
        elif manifest.git_copy is not None:
            self._restore_damaged(
                [item.worktree for item in included if item.worktree is not None]
            )
        for checkout in included:
            if checkout.worktree is None:
                result.root.mkdir(exist_ok=True)
                self._put_files(checkout, result.root)
                self._accept_filtered(checkout, result.root)
        # In this order, one that is nested in another comes after it.
        worktrees = [item for item in included if item.worktree is not None]
        for checkout in sorted(worktrees, key=lambda item: item.path or ""):
            self._restore_worktree(checkout)
        self._remove_extra_refs()
        self._restore_rules()
        result.links = restore_links(
            manifest,
            result.places,
            self._moves,
            has_index=self._git_directory is not None,
        )
        result.problems += finish_files(self._archive.unpacked, self._new_path)
        if self._damaged is not None:
            leftovers = Path(self._archive.root / "leftovers")
            if set_leftovers_aside(self._damaged, leftovers):
                result.set_aside.leftovers = leftovers
        if result.set_aside:
            directory = self._new_sibling([f"{result.root.name}-not-in-effect"])
            damaged = self._damaged
            write_set_aside(
                result.set_aside,
                damaged.files if damaged else self._archive.root / GIT_DIRECTORY,
                self._git_directory or result.root / ".git",
                directory,
            )
        return result

    def _new_sibling(self, names: list[str]) -> Path:
        """A path in the destination with the first name that is free."""
        candidates = [name for name in names if name and not is_git_name(name)]
        number = 2
        while _folded(candidates[0]) in self._taken:
            if len(candidates) == 1:
                candidates.append(f"{names[-1]}-{number}")
                number += 1
            del candidates[0]
        self._taken.add(_folded(candidates[0]))
        path = self._destination / candidates[0]
        self._created.append(path)
        return path

    def _make_git_directory(self) -> Path:
        """The new place of the git directory, which is like the old one."""
        manifest, root = self._manifest, self._result.root
        directory = root / ".git"
        if manifest.is_bare and manifest.git_directory == manifest.path:
            directory = root
        else:
            root.mkdir()
            if manifest.is_bare and manifest.git_directory == f"{manifest.path}/.bare":
                directory = root / ".bare"
                (root / ".git").write_text("gitdir: ./.bare\n")
        return directory

    def _restore_damaged(self, worktrees: list[str]) -> None:
        """Restore what git can use of a repository that it couldn't use as it was."""
        result = self._result
        copy = self._archive.root / GIT_COPY
        damaged = self._damaged = rebuild_damaged(
            copy,
            self._archive.root / "from-copy",
            self._make_git_directory(),
            worktrees,
        )
        self._git_directory = damaged.directory
        result.problems += damaged.problems
        result.set_aside = damaged.set_aside
        if damaged.directory is not None and not self._manifest.is_bare:
            run_git(damaged.directory, "config", "core.bare", "false", isolated=True)
            if any(it.worktree is None for it in self._manifest.checkouts):
                self._restore_damaged_checkout(None, damaged.directory)
        elif damaged.directory is None and result.root.is_dir():
            # There is nothing for it to lead to.
            (result.root / ".git").unlink(missing_ok=True)

    def _restore_damaged_checkout(self, worktree: str | None, place: Path) -> None:
        damaged = self._damaged
        assert damaged is not None and damaged.directory is not None
        name = checkout_directory(worktree)
        problem = restore_index(damaged, worktree, place)
        if problem is not None:
            self._result.problems.append(f"{display_path(name)}: {problem}")
        self._restore_state(name, damaged.files / name, place, damaged.directory)

    def _restore_repository(self) -> None:
        manifest, root = self._manifest, self._result.root
        directory = self._git_directory = self._make_git_directory()
        try:
            repository = rebuild_repository(self._archive, directory, self._base)
        except BaseMissing as exc:
            self._result.base_missing = exc
            self._git_directory = None
            shutil.rmtree(root, ignore_errors=True)
            return
        restore_lfs_objects(self._archive.root, manifest.files, directory)
        move_keys(self._archive.root / GIT_DIRECTORY, directory)
        self._result.problems += repository.problems
        if repository.lacking:
            names = [f"{name} at {of}" for name, of in repository.lacking.items()]
            self._result.problems.append(
                "refs that aren't restored, because their commits aren't on the remote "
                f"any more: {_names(names)}"
            )
        self._result.set_aside = repository.set_aside
        if not manifest.is_bare:
            run_git(directory, "config", "core.bare", "false", isolated=True)
            for checkout in manifest.checkouts:
                if checkout.worktree is None:
                    self._restore_checkout(checkout, root, directory)

    def _restore_checkout(
        self, checkout: SavedCheckout, place: Path, git_directory: Path
    ) -> None:
        """Restore everything of a Checkout that git knows of."""
        assert self._git_directory is not None and checkout.head is not None
        name = git_files_directory(checkout.directory)
        files = self._archive.root / name
        assert self._manifest.git is not None
        lacking = []
        try:
            lacking = check_out(
                place,
                checkout.head,
                files,
                self._saved_files(checkout),
                is_partial=self._manifest.git.is_partial,
            )
        except TreeMissing as exc:
            problem = f"{display_path(str(place))} has only the saved files: {exc}"
            self._result.problems.append(problem)
        if lacking:
            self._result.problems.append(
                "files that aren't here, because this is a partial clone and only its "
                f"remote has their content: {_names(lacking)}. `git restore .` in "
                f"{display_path(str(place))} gets them"
            )
        for ref in checkout.extra_refs:
            if ref.stands_for not in (None, INDEX):
                run_git(
                    place, "update-ref", ref.stands_for, ref.object_id, isolated=True
                )
        directory = checkout.directory
        self._restore_state(directory, files, git_directory, self._git_directory)

    def _restore_state(
        self, name: str, files: Path, git_directory: Path, repository: Path
    ) -> None:
        """Restore the state files and settings of the Checkout called `name`."""
        found = operations(files / STATE)
        if found:
            self._result.in_progress[name] = found
        restore_state_files(git_directory, files)
        restore_worktree_settings(
            git_directory,
            repository,
            files / WORKTREE_CONFIG,
            f"{name}/{WORKTREE_CONFIG}",
            self._result.set_aside,
        )

    def _saved_files(self, checkout: SavedCheckout) -> set[str]:
        """The files of a Checkout that the Archive has a copy of."""
        prefix = f"{checkout.directory}/"
        return {
            path.removeprefix(prefix)
            for path in self._manifest.files
            if path.startswith(prefix)
        }

    def _accept_filtered(self, checkout: SavedCheckout, place: Path) -> None:
        if self._git_directory is not None:
            files = self._archive.root / git_files_directory(checkout.directory)
            accept_filtered(place, files, self._saved_files(checkout))

    def _restore_worktree(self, checkout: SavedCheckout) -> None:
        assert checkout.worktree is not None and checkout.path is not None
        place = self._nested_place(checkout.path)
        if place is None:
            name = PurePosixPath(checkout.path).name
            place = self._new_sibling([name, checkout.worktree])
        place.mkdir(parents=True, exist_ok=True)
        self._moves[checkout.path] = place
        if self._git_directory is not None:
            damaged = self._damaged
            head = damaged.heads[checkout.worktree] if damaged else checkout.head
            assert head is not None
            link_worktree(self._git_directory, checkout.worktree, place, head)
            git_directory = self._git_directory / "worktrees" / checkout.worktree
            if damaged:
                self._restore_damaged_checkout(checkout.worktree, git_directory)
            else:
                self._restore_checkout(checkout, place, git_directory)
        self._put_files(checkout, place)
        self._accept_filtered(checkout, place)

    def _nested_place(self, path: str) -> Path | None:
        """Where a worktree goes that was inside a restored directory of the Project."""
        parents = [str(item) for item in PurePosixPath(path).parents]
        parent = next((item for item in parents if item in self._moves), None)
        if parent is None:
            return None
        place = self._moves[parent]
        parts = PurePosixPath(path).relative_to(parent).parts
        git_directory = self._git_directory
        if place == git_directory and plain_name(parts[0]) in _GIT_DIRECTORY_NAMES:
            return None
        for part in parts:
            place = place / part
            # Its files must not end up where git looks for programs to run.
            if is_git_name(part):
                return None
            if os.path.lexists(place) and not _is_directory(place):
                return None
            # The file system may know the git directory by other names as well.
            if git_directory and place.exists() and place.samefile(git_directory):
                return None
        if place.exists() and any(place.iterdir()):
            return None
        return place

    def _put_files(self, checkout: SavedCheckout, place: Path) -> None:
        """Move the unpacked files of a Checkout over what is there from git."""
        self._result.places[checkout.directory] = place
        source = self._archive.root / checkout.directory
        to_merge = [(source, place)] if source.exists() else []
        while to_merge:
            directory, target = to_merge.pop()
            for entry in list(os.scandir(directory)):
                new = target / entry.name
                is_directory = entry.is_dir(follow_symlinks=False)
                if _is_directory(new):
                    if is_directory:
                        to_merge.append((Path(entry.path), new))
                        continue
                    shutil.rmtree(new)
                elif is_directory and os.path.lexists(new):
                    new.unlink()
                # This replaces a symlink, and doesn't write to where it leads.
                os.replace(entry.path, new)

    def _remove_extra_refs(self) -> None:
        """Remove the refs that only the bundle had, but keep those for worktrees that
        aren't restored."""
        git = self._manifest.git
        if self._git_directory is None or git is None:
            return
        checkouts = self._manifest.checkouts
        restored = {item.worktree for item in checkouts if item.is_included}
        kept_refs, kept_work = self._result.kept_refs, self._result.kept_work
        for worktree, head in sorted(git.worktree_heads.items()):
            if head.saved_as is not None and worktree not in restored:
                kept_refs[head.saved_as] = worktree
        for item in checkouts:
            for ref in [] if item.worktree in restored else item.extra_refs:
                what = "staged content" if ref.stands_for == INDEX else "in progress"
                name = display_path(item.worktree or "main checkout")
                kept_work[ref.saved_as] = f"{name}, {what}"
        unused = git.extra_refs.keys() - kept_refs.keys() - kept_work.keys()
        commands = "".join(f"delete {name}\n" for name in sorted(unused))
        run_git(
            self._git_directory,
            "update-ref",
            "--stdin",
            stdin=os.fsencode(commands),
            isolated=True,
        )

    def _restore_rules(self) -> None:
        """Write the Rules of a bare repository, which aren't in any Checkout."""
        root = self._result.root
        if self._manifest.is_bare and self._manifest.rules and root.is_dir():
            with open(root / RULES_FILE_NAME, "xb") as file:
                file.write(self._manifest.rules.encode(errors="surrogateescape"))

    def _new_path(self, name: str) -> Path | None:
        for directory, place in self._result.places.items():
            if name == directory or name.startswith(f"{directory}/"):
                return place / name[len(directory) + 1 :]
        return None


def _names(paths: list[str]) -> str:
    names = ", ".join(map(display_path, paths[:_MAX_NAMES]))
    more = len(paths) - _MAX_NAMES
    return f"{names} and {more:,} more" if more > 0 else names


def finish_files(
    unpacked: UnpackedArchive, new_path: Callable[[str], Path | None]
) -> list[str]:
    """Set the modes and times of directories, once nothing more is added to them.

    `new_path` gives the place of a path in the Archive, if it has one. Returns problems
    with metadata.
    """
    problems = []
    lost = [str(new_path(name) or name) for name in unpacked.lost_modes]
    if lost:
        problems.append(
            "files without their mode, because the file system refused it or "
            f"others could have acted as you: {_names(lost)}"
        )
    failed = 0
    directories = unpacked.directories
    for name in sorted(directories, key=lambda name: -name.count("/")):
        path = new_path(name)
        if path is None or not _is_directory(path):
            continue
        metadata = directories[name]
        mode = metadata.mode & ~stat.S_ISUID | stat.S_IRWXU
        try:
            os.chmod(path, mode)
            os.utime(path, ns=(metadata.mtime_ns, metadata.mtime_ns))
        except (OSError, OverflowError):
            failed += 1
    if failed:
        problems.append(f"the mode or time of {failed:,} directories couldn't be set")
    return problems


def _is_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False


def _folded(name: str) -> str:
    """The same for names that some file system can't tell apart."""
    return unicodedata.normalize("NFC", name).casefold()
