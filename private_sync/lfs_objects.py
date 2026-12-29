"""Find, save and restore the files that Git LFS keeps for a repository.

git has only a pointer to each of them, so a history without them is incomplete. The
files are in a store, in `lfs/objects/` of the git directory unless `lfs.storage` names
another place, under their SHA-256. An Archive has those that commits on no remote,
stashes, staged content or an operation in progress need, unless it has the same content
as a file of a Checkout.

Everything here takes a git directory, and works for any repository. Neither Git LFS nor
a filter is run, and no remote is contacted.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive import ArchiveWriter, SavedFile
from private_sync.checkout import Notice, ScannedFile
from private_sync.git_status import (
    GitError,
    filter_names,
    index_entries,
    remote_urls,
    run_git,
)
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.lfs_pointers import SIZE_LIMIT, Pointer, pointers_of
from private_sync.object_files import MAY_LACK_OBJECTS, OBJECTS, borrowed_directories
from private_sync.object_lookup import OBJECT_IDS
from private_sync.paths import display_path
from private_sync.quantities import count
from private_sync.sampling import sample_files
from private_sync.saved_state import (
    GIT_DIRECTORY,
    LFS_CHECKED_OUT,
    LFS_OBJECTS,
    STATE_DIRECTORIES,
    STATE_FILES,
    git_directories,
)
from private_sync.unpushed_history import not_on, tracked_remotes

LFS_NOT_SAVED = "lfs-object-not-saved"
LFS_ON_REMOTE = "lfs-objects-on-remote"

_NAME = re.compile(r"[0-9a-f]{64}")
_FILTER = "lfs"
_MAX_NAMES = 3


@dataclass(frozen=True, slots=True)
class LfsObject:
    """The content of a file, which is in the directory `store` under its SHA-256.

    `path` is that of a file with this content in some commit, or empty.
    """

    name: str
    size: int
    path: str
    store: Path

    @property
    def place(self) -> Path:
        return self.store / object_path(self.name)


@dataclass
class LfsObjects:
    """What the history needs of the store of Git LFS.

    `needed` are those that are there. `lacking` maps the names of others to a path that
    each has in some commit. `may_be_on_remote` means that there is a remote, but
    nothing shows what is on it. `copies` counts the unchanged files of Checkouts by
    their SHA-256 and their Layer. `compressed_sizes` are estimates by SHA-256, once
    `sample` has made them.
    """

    git_directory: Path
    stores: list[Path]
    remotes: list[str]
    needed: list[LfsObject] = field(default_factory=list)
    lacking: dict[str, str] = field(default_factory=dict)
    may_be_on_remote: bool = False
    copies: dict[str, Counter[str]] = field(default_factory=dict)
    compressed_sizes: dict[str, int] = field(default_factory=dict)

    def sample(self) -> None:
        """Estimate how well each object can be compressed."""
        samples = sample_files([(str(it.place), it.size) for it in self.needed])
        self.compressed_sizes = {
            item.name: sample.compressed_size
            for item, sample in zip(self.needed, samples, strict=True)
        }

    def compressed_size(self, objects: Iterable[LfsObject]) -> int:
        """The estimated size of some of `needed` in an Archive."""
        return sum(self.compressed_sizes[item.name] for item in objects)

    def to_save(self, cut_off: Layer) -> list[LfsObject]:
        """Those of `needed` that an Archive with this Cut-off has no other copy of."""
        return [
            item
            for item in self.needed
            if _is_left_to_history(self.copies.get(item.name, Counter()), cut_off)
        ]

    def change_by_move(
        self, files: Iterable[ScannedFile], layer: str | None, cut_off: Layer
    ) -> tuple[list[LfsObject], list[LfsObject]]:
        """What `to_save` would have in addition if these files were in another Layer,
        or in none, and what it would no longer have."""
        moved: dict[str, Counter[str]] = {}
        for file in files:
            if file.lfs_object is not None:
                moved.setdefault(file.lfs_object, Counter())[file.assignment.layer] += 1
        added, removed = [], []
        for item in self.needed:
            before = self.copies.get(item.name, Counter())
            after = before - moved.get(item.name, Counter())
            if layer is not None and item.name in moved:
                after[layer] += 1
            was_saved = _is_left_to_history(before, cut_off)
            is_saved = _is_left_to_history(after, cut_off)
            if is_saved and not was_saved:
                added.append(item)
            elif was_saved and not is_saved:
                removed.append(item)
        return added, removed

    def problem(self) -> Notice | None:
        """What to say if some are neither in the store nor in a Checkout."""
        lacking = {
            name: path for name, path in self.lacking.items() if name not in self.copies
        }
        if not lacking:
            return None
        message = (
            f"{_objects(len(lacking))} that commits on no remote, stashes or staged "
            f"content need can't be saved, because Git LFS doesn't have the content "
            f"here: {_examples(lacking)}"
        )
        if self.may_be_on_remote:
            message += (
                ". The remote may have it. Nothing here shows which commits are there, "
                "because there are no remote-tracking branches"
            )
        return Notice(LFS_NOT_SAVED, "", message)

    def count_on_remote(self, saved: Mapping[str, object]) -> int:
        """How many the store has that only commits on a remote need, without those in
        `saved`. This may read the whole history. Raises GitError."""
        if not self.remotes:
            return 0
        others = set(_names_in(self.stores)) - {item.name for item in self.needed}
        others -= saved.keys()
        if not others:
            return 0
        pushed = _pointers(self.git_directory, _of_remotes(self.remotes))
        return len(others & {pointer.name for pointer, _ in pushed})


def count_copies(files: Iterable[ScannedFile]) -> dict[str, Counter[str]]:
    """Count unchanged files of Git LFS for `LfsObjects.copies`."""
    copies: dict[str, Counter[str]] = {}
    for file in files:
        if file.lfs_object is not None and file.assignment.layer is not None:
            copies.setdefault(file.lfs_object, Counter())[file.assignment.layer] += 1
    return copies


def _is_left_to_history(copies: Counter[str], cut_off: Layer) -> bool:
    """Whether an Archive with this Cut-off has none of these copies of an object."""
    layers = LAYERS[: LAYERS.index(cut_off) + 1]
    return HISTORY in layers and not any(copies[layer.name] > 0 for layer in layers)


def _objects(number: int) -> str:
    return count(number, "Git LFS object")


def _examples(objects: Mapping[str, str]) -> str:
    """Name some objects by a path, or else by their checksums."""
    shown = [
        display_path(path) if path else name
        for name, path in sorted(objects.items(), key=lambda item: (item[1], item[0]))
    ]
    more = len(shown) - _MAX_NAMES
    names = ", ".join(shown[:_MAX_NAMES])
    return f"{names} and {more:,} more" if more > 0 else names


def object_path(name: str) -> str:
    """Where a store has an object, as a relative path."""
    return f"{name[:2]}/{name[2:4]}/{name}"


def find_lfs_objects(git_directory: Path) -> LfsObjects | None:
    """Look for what the history of a repository needs. Raises GitError.

    Returns None at once for a repository without a store and without the filter of Git
    LFS. Otherwise this goes through all commits that are on no remote.
    """
    stores = [path for path in _stores(git_directory) if path.is_dir()]
    if not stores and _FILTER not in filter_names(git_directory):
        return None
    urls = remote_urls(git_directory)
    refs = run_git(git_directory, "for-each-ref", "--format=%(refname)", "refs/remotes")
    result = LfsObjects(git_directory, stores, tracked_remotes(refs.splitlines(), urls))
    tips = _tips(git_directory)
    lacking: dict[str, str] = {}
    for pointer, path in _pointers(
        git_directory, ["--all", *not_on(result.remotes)], tips
    ):
        store = next((it for it in stores if _is_there(it, pointer)), None)
        if store is None:
            lacking[pointer.name] = path
        else:
            result.needed.append(LfsObject(pointer.name, pointer.size, path, store))
    if lacking and result.remotes:
        # A new commit can bring back a file from an old one, without its content.
        for pointer, _ in _pointers(git_directory, _of_remotes(result.remotes)):
            lacking.pop(pointer.name, None)
    result.lacking = lacking
    result.may_be_on_remote = not result.remotes and any(urls.values())
    return result


def _of_remotes(remotes: Sequence[str]) -> list[str]:
    return [f"--remotes={name}" for name in remotes]


def _stores(git_directory: Path) -> list[Path]:
    """Where Git LFS looks for objects, also for those of repositories that this one
    borrows from. Relative to the git directory, as Git LFS takes the setting."""
    try:
        setting = run_git(git_directory, "config", "--get", "lfs.storage")
    except GitError as exc:
        if exc.exit_code != 1:
            raise
        setting = ""
    own = git_directory / (setting.removesuffix("\n") or "lfs") / OBJECTS
    borrowed = borrowed_directories(git_directory / OBJECTS)
    return [own, *(path.parent / "lfs" / OBJECTS for path in borrowed)]


def _is_there(store: Path, pointer: Pointer) -> bool:
    place = store / object_path(pointer.name)
    try:
        info = os.stat(place)
    except OSError:
        return False
    is_whole = stat.S_ISREG(info.st_mode) and info.st_size == pointer.size
    return is_whole and os.access(place, os.R_OK)


def _names_in(stores: Iterable[Path]) -> Iterator[str]:
    for store in stores:
        for _, _, filenames in os.walk(store):
            yield from filter(_NAME.fullmatch, filenames)


def _tips(git_directory: Path) -> set[str]:
    """Objects that no ref leads to: older stashes, staged content, and what the state
    files of an operation in progress name."""
    stashes = run_git(git_directory, "rev-list", "-g", "--ignore-missing", "refs/stash")
    found = {*stashes.split()}
    for directory in git_directories(git_directory).values():
        if (directory / "index").exists():
            try:
                found |= _staged(directory)
            except GitError:
                pass  # The plan has a problem for an index that git can't read.
        for file in _state_files(directory):
            try:
                found.update(map(os.fsdecode, OBJECT_IDS.findall(file.read_bytes())))
            except OSError:
                continue
    return found


def _staged(directory: Path) -> set[str]:
    """The blobs in the index of a Checkout that HEAD doesn't have at their paths."""
    changes = run_git(
        directory, "diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z",
        "--no-ext-diff", "--ignore-submodules=all", reads_index=True,
    )  # fmt: skip
    # Each path follows ":<mode> <new mode> <id> <new id> <status>".
    found = {fields.split(" ")[3] for fields in changes.split("\0")[:-1:2]}
    found.update(entry.object_id for entry in index_entries(directory) if entry.stage)
    return {name for name in found if name.strip("0")}


def _state_files(directory: Path) -> Iterator[Path]:
    yield from (directory / name for name in STATE_FILES)
    for name in STATE_DIRECTORIES:
        yield from (path for path in (directory / name).glob("*") if path.is_file())


def _pointers(
    git_directory: Path, revisions: Sequence[str], tips: Collection[str] = ()
) -> list[tuple[Pointer, str]]:
    """Each pointer in some commits once, sorted, with the path of a file that has it.

    `revisions` are arguments of `git rev-list`, and `tips` names more objects, of which
    some may not exist.
    """
    listed = run_git(
        git_directory, "--no-replace-objects", "rev-list", "--objects",
        "--ignore-missing", "--missing=allow-promisor",
        f"--filter=blob:limit={SIZE_LIMIT}", "--stdin", *revisions,
        stdin="".join(f"{name}\n" for name in sorted(tips)).encode(),
        settings=MAY_LACK_OBJECTS,
    )  # fmt: skip
    paths: dict[str, str] = {}
    for line in filter(None, listed.split("\n")):
        name, separator, path = line.partition(" ")
        if separator or name in tips:  # Any other is a commit.
            paths[name] = path
    found: dict[Pointer, str] = {}
    for name, pointer in pointers_of(git_directory, paths).items():
        found[pointer] = max(found.get(pointer, ""), paths[name])
    return sorted(found.items(), key=lambda item: item[0].name)


# Saving them.


@dataclass
class SavedLfsObjects:
    """What was written, by path in the Archive below the directory of the repository's
    files of git, and the objects that couldn't be."""

    files: dict[str, SavedFile] = field(default_factory=dict)
    lost: dict[str, str] = field(default_factory=dict)

    def problem(self) -> Notice | None:
        if not self.lost:
            return None
        message = (
            f"{_objects(len(self.lost))} that commits on no remote, stashes or staged "
            "content need can't be saved, because the file that Git LFS has is "
            f"damaged, unreadable or gone: {_examples(self.lost)}"
        )
        return Notice(LFS_NOT_SAVED, "", message)


def save_lfs_objects(
    objects: LfsObjects,
    copies: Mapping[str, str],
    writer: ArchiveWriter,
    temporary: Path,
    into: str = GIT_DIRECTORY,
) -> SavedLfsObjects:
    """Write what an Archive needs of the store to its directory `into`.

    `copies` has the path in the Archive of each file that is there already, by SHA-256.
    Those of needed objects are listed, so that a restore can fill the store with them.
    `temporary` is an existing directory. Raises OSError if the Archive can't be used.
    """
    result = SavedLfsObjects()
    checked_out = []
    for item in objects.needed:
        if item.name in copies:
            checked_out += [item.name, copies[item.name]]
        elif (saved := _save(item, writer, into)) is not None:
            result.files[f"{LFS_OBJECTS}/{object_path(item.name)}"] = saved
        else:
            result.lost[item.name] = item.path
    for name, path in objects.lacking.items():
        if name in copies:
            checked_out += [name, copies[name]]
        elif name in objects.copies:  # The Cut-off leaves the only copy out.
            result.lost[name] = path
    if checked_out:
        file = temporary / LFS_CHECKED_OUT
        file.parent.mkdir()
        file.write_bytes(os.fsencode("".join(f"{text}\0" for text in checked_out)))
        saved = writer.copy(temporary, LFS_CHECKED_OUT, into).saved
        assert saved is not None
        result.files[LFS_CHECKED_OUT] = saved
    return result


def _save(item: LfsObject, writer: ArchiveWriter, into: str) -> SavedFile | None:
    """Copy an object whose content matches its name, or return None."""
    try:
        if _checksum(item.place) != item.name:
            return None
    except OSError:
        return None
    into = f"{into}/{LFS_OBJECTS}"
    saved = writer.copy(item.store, object_path(item.name), into).saved
    if saved is not None and saved.sha256 != item.name:
        # It is in the Archive already, where nothing can take it out.
        raise OSError(f"{item.place} changed while it was copied")
    return saved


# Restoring them, from an Archive that may come from anyone.


def is_lfs_file(name: str, saved: SavedFile) -> bool:
    """Whether a file below `git/` has one of the names used here, and the content that
    its name promises."""
    if saved.target is not None or saved.sha256 is None:
        return False
    is_object = name == f"{LFS_OBJECTS}/{object_path(saved.sha256)}"
    return is_object or name == LFS_CHECKED_OUT


def checked_out_objects(
    archive: Path, files: Mapping[str, SavedFile], directory: str = GIT_DIRECTORY
) -> dict[str, str]:
    """The path in an unpacked Archive of each object that is a file of a Checkout.

    `files` are those of all Checkouts, whose checksums have been compared. Raises
    GitError if the list names anything else.
    """
    file = archive / directory / LFS_CHECKED_OUT
    if not file.exists():
        return {}
    *fields, end = os.fsdecode(file.read_bytes()).split("\0")
    found = dict(zip(fields[::2], fields[1::2], strict=False))
    is_right = not end and len(fields) % 2 == 0
    if not is_right or any(
        not _NAME.fullmatch(name) or path not in files or files[path].sha256 != name
        for name, path in found.items()
    ):
        raise GitError("the list of Git LFS objects in the Archive is wrong")
    return found


def collect_lfs_objects(
    archive: Path, files: Mapping[str, SavedFile], directory: str = GIT_DIRECTORY
) -> None:
    """Complete the store of a repository in an unpacked Archive with the files of
    Checkouts, while all of those are in their places. Raises GitError or OSError."""
    for name, path in checked_out_objects(archive, files, directory).items():
        if (archive / path).exists():  # Some names aren't unpacked.
            shutil.copyfile(archive / path, _new_place(archive / directory, name))


def move_lfs_objects(
    source: Path, git_directory: Path, *, is_checked: bool = False
) -> None:
    """Move the objects of one store to that of a new repository.

    Any file whose name isn't the checksum of its content stays, unless `is_checked`
    says that they have been compared. There must be no symlinks around or in `source`.
    """
    for dirpath, _, filenames in os.walk(source):
        for name in filter(_NAME.fullmatch, filenames):
            file = Path(dirpath, name)
            if file != source / object_path(name):
                continue
            if is_checked or _checksum(file) == name:
                os.replace(file, _new_place(git_directory, name))


def _checksum(file: Path) -> str:
    with open(file, "rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()


def _new_place(git_directory: Path, name: str) -> Path:
    place = git_directory / LFS_OBJECTS / object_path(name)
    place.parent.mkdir(parents=True, exist_ok=True)
    return place


def on_remote_notice(number: int) -> Notice:
    verb = "isn't" if number == 1 else "aren't"
    message = (
        f"{_objects(number)} that only commits on a remote need {verb} saved. "
        "`git lfs fetch --all` gets them from there"
    )
    return Notice(LFS_ON_REMOTE, "", message)
