"""Delete old Archives from a Repo Folder, for a Target with `keep`.

This is the only code that deletes finished Archives. When in doubt, it keeps a file.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from private_sync.archive import ArchiveName


@dataclass
class OldArchives:
    """What happened to the old Archives of the same kind as a new one.

    `deleted` and `failed` have file names in the Repo Folder. `failed` also has the
    reasons. `waiting` counts those that a signal saved from being deleted, and
    `not_older` those that don't have an earlier date than the new Archive. `error` says
    why nothing could be deleted at all.
    """

    keep: int
    deleted: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    waiting: int = 0
    not_older: int = 0
    error: str | None = None


def delete_old_archives(
    target: Path,
    new: Path,
    size: int,
    name: ArchiveName,
    created: datetime,
    keep: int,
    *,
    should_stop: Callable[[], bool],
) -> OldArchives:
    """Leave the Archive `new` and the newest `keep - 1` that are older than it.

    Call this only for an Archive that is complete and has no problems, while its run
    still has the lock of the Project. `new` must be below the directory `target` and
    have `size` bytes. `name` and `created` are what its name was made from.

    Archives with the same Project name, Cut-off and worktree setting count together,
    whether they are encrypted or not. One that isn't older than `new` is never deleted
    and doesn't count, because either a clock was wrong or another run has just made it.

    Never raises OSError, because the new Archive is saved whatever happens here.
    """
    result = OldArchives(keep)
    try:
        folder = _open_folder(target, new.parent)
    except OSError as exc:
        result.error = _reason(exc)
        return result
    try:
        if not _is_file_with_size(folder, new.name, size):
            result.error = "the new Archive isn't there any more"
            return result
        found = _find(folder, name)
        found.pop(new.name, None)
        older = [file for file, date in found.items() if date < created]
        older.sort(key=lambda file: (found[file], file), reverse=True)
        result.not_older = len(found) - len(older)
        # The oldest go first, so that stopping halfway leaves the newest.
        surplus = older[keep - 1 :][::-1]
        for position, file in enumerate(surplus):
            if should_stop():
                result.waiting = len(surplus) - position
                break
            _delete(folder, file, result)
    except OSError as exc:
        result.error = _reason(exc)
    finally:
        with suppress(OSError):
            os.close(folder)
    return result


def _open_folder(target: Path, folder: Path) -> int:
    """Open a Repo Folder without following symlinks below the Target.

    A symlink could lead to the Repo Folder of another Project or Machine.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY
    descriptor = os.open(target, flags)
    path = target
    for part in folder.relative_to(target).parts:
        path /= part
        parent = descriptor
        try:
            if stat.S_ISLNK(os.lstat(part, dir_fd=parent).st_mode):
                raise OSError(0, f"{path} is a symlink, which could lead to others")
            descriptor = os.open(part, flags | os.O_NOFOLLOW, dir_fd=parent)
        finally:
            os.close(parent)
    return descriptor


def _find(folder: int, name: ArchiveName) -> dict[str, datetime]:
    """The dates of all Archives of this kind, by file name."""
    names = [replace(name, is_encrypted=encrypted) for encrypted in (True, False)]
    found = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            for candidate in names:
                created = candidate.date_in(entry.name)
                if created and entry.is_file(follow_symlinks=False):
                    found[entry.name] = created
    return found


def _is_file_with_size(folder: int, name: str, size: int) -> bool:
    try:
        info = os.lstat(name, dir_fd=folder)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == size


def _delete(folder: int, name: str, result: OldArchives) -> None:
    try:
        os.unlink(name, dir_fd=folder)
    except FileNotFoundError:
        pass  # Someone else has just deleted it.
    except OSError as exc:
        result.failed.append((name, _reason(exc)))
    else:
        result.deleted.append(name)


def _reason(exc: OSError) -> str:
    return exc.strerror or str(exc)
