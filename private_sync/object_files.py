"""Find and copy the files in which git keeps the objects of a repository.

A shallow or partial clone lacks some of its history, which a git bundle can't
represent. An Archive therefore has these files as they are, together with the list of
refs.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from private_sync.git_status import GitError
from private_sync.paths import quote_path, unquote_path

OBJECTS = "objects"
SHALLOW = "shallow"
PACKED_REFS = "packed-refs"

# Loose objects and packs. Everything else in the directory is a cache that git can make
# again, a lock, a file that git hasn't finished, or refers to other directories.
_OBJECT_FILE = re.compile(
    r"[0-9a-f]{2}/(?:[0-9a-f]{38}|[0-9a-f]{62})"
    r"|pack/pack-(?:[0-9a-f]{40}|[0-9a-f]{64})\.(?:pack|idx|promisor)"
)
_ATTEMPTS = 3
# git follows no more of them from one repository to the next.
_MAX_BORROWING = 5

# With this, git accepts that a partial clone lacks what its remote has promised to
# keep. The remote doesn't exist, and `run_git` keeps git from fetching anything.
MAY_LACK_OBJECTS = {"remote.private-sync.promisor": "true"}


@dataclass(frozen=True, slots=True)
class ObjectFile:
    """A file with the path `name` below a directory `root` of git objects."""

    root: Path
    name: str

    @property
    def size(self) -> int:
        try:
            return os.lstat(self.root / self.name).st_size
        except OSError:
            return 0


def is_object_file(name: str) -> bool:
    return _OBJECT_FILE.fullmatch(name) is not None


def object_directories(git_directory: Path) -> list[Path]:
    """Where a repository has its objects: its own directory, and those it borrows from.

    This doesn't need git, which may refuse to use the repository.
    """
    own = Path(os.path.realpath(git_directory / OBJECTS))
    return [own, *borrowed_directories(own)]


def borrowed_directories(objects: Path) -> list[Path]:
    """The directories that `git clone --shared` or `--reference` made another one use.

    See `objects/info/alternates` in gitrepository-layout(5).
    """
    own = Path(os.path.realpath(objects))
    found: list[Path] = []
    to_read = [(own, 0)]
    while to_read:
        directory, depth = to_read.pop(0)
        try:
            content = (directory / "info" / "alternates").read_bytes()
        except OSError:
            continue
        for line in os.fsdecode(content).split("\n"):
            path = unquote_path(line)
            # git accepts relative paths only in the first of these files.
            if not path or line.startswith("#") or (depth and not os.path.isabs(path)):
                continue
            place = Path(os.path.realpath(own / path))
            if place != own and place not in found and place.is_dir():
                found.append(place)
                if depth < _MAX_BORROWING:
                    to_read.append((place, depth + 1))
    return found


def borrow_objects(repository: Path, directories: list[Path]) -> None:
    """Let a repository of private-sync use the objects in these directories.

    git ignores relative paths in the alternates of alternates, and stops after a few
    levels, so the list has to be complete. Nothing may be written to `repository` from
    then on, because git sets the time of an object that it finds in one of the
    directories when it is about to write the same one.
    """
    info = repository / OBJECTS / "info"
    info.mkdir(exist_ok=True)
    lines = [quote_path(str(path)) for path in directories]
    (info / "alternates").write_text("\n".join(lines) + "\n")


def is_shallow_clone(git_directory: Path) -> bool:
    return (git_directory / SHALLOW).exists()


def is_partial_clone(directories: list[Path]) -> bool:
    """Whether the objects are from a clone with a filter. git marks its packs."""
    return any(
        next((path / "pack").glob("*.promisor"), None) is not None
        for path in directories
    )


def find_object_files(directories: list[Path]) -> list[ObjectFile]:
    """The files with objects, sorted by name, each name once."""
    found: dict[str, ObjectFile] = {}
    for root in directories:
        for name in _names(root):
            found.setdefault(name, ObjectFile(root, name))
    return [found[name] for name in sorted(found)]


def _names(root: Path) -> list[str]:
    names: list[str] = []
    try:
        directories = [entry.name for entry in os.scandir(root) if entry.is_dir()]
    except OSError as exc:
        raise GitError(f"can't read {root}: {exc.strerror}") from exc
    for directory in directories:
        if directory != "pack" and not re.fullmatch("[0-9a-f]{2}", directory):
            continue
        try:
            entries = os.listdir(root / directory)
        except FileNotFoundError:
            continue  # git removes directories that have become empty.
        except OSError as exc:
            message = f"can't read {root / directory}: {exc.strerror}"
            raise GitError(message) from exc
        names += [f"{directory}/{entry}" for entry in entries]
    return [name for name in names if is_object_file(name)]


def copy_object_files(directories: list[Path], into: Path) -> None:
    """Copy all files with objects into a new directory.

    git never changes such a file, but `git gc` replaces them by others. If one goes
    away meanwhile, this starts again. Raises GitError if a file can't be read.
    """
    for attempt in range(1, _ATTEMPTS + 1):
        into.mkdir()
        try:
            for file in find_object_files(directories):
                target = into / file.name
                target.parent.mkdir(exist_ok=True)
                shutil.copy2(file.root / file.name, target)
            return
        except FileNotFoundError as exc:
            if attempt == _ATTEMPTS:
                raise GitError(f"its objects keep changing: {exc}") from exc
            shutil.rmtree(into)
        except PermissionError as exc:
            raise GitError(f"can't read its objects: {exc}") from exc
