"""Let one backup of a Project run at a time, and clean up after killed runs.

Everything in the cache directory belongs to a lock file there. The system releases the
lock when the process ends, however that happens, so what has a free lock is left over.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
from collections.abc import Collection, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from private_sync.user_directories import cache_directory

# Begins the names of what `private_directory` creates.
_PRIVATE = "run-"
_LOCK = ".lock"
_PRIVATE_DIGITS = 16
# A lock file, or the directory that belongs to it. Only these are ever removed.
_LEFTOVER = re.compile(rf"({_PRIVATE}[0-9a-f]{{{_PRIVATE_DIGITS}}})(?:{_LOCK}|-.+)")


class AlreadyRunning(Exception):
    """Another run has the lock of this Project."""


class ExclusiveRun:
    """A run that has the lock of its Project.

    `directory` is for temporary files. The lock file lists unfinished files on Targets,
    so that the next run can remove those that a killed run left behind.
    """

    def __init__(self, descriptor: int) -> None:
        self.directory = Path()
        self._descriptor = descriptor
        self._unfinished = [Path(path) for path in _read(descriptor)["unfinished"]]

    def add_unfinished(self, path: Path) -> None:
        """Remember a file that is about to be created, until it is gone."""
        self._unfinished.append(path)
        self.save()

    def forget_unfinished(self, path: Path) -> None:
        self._unfinished.remove(path)
        self.save()

    def save(self) -> None:
        paths = [str(path) for path in self._unfinished]
        content = json.dumps({"process": os.getpid(), "unfinished": paths}).encode()
        # In this order, a run killed in between leaves a file that can be read.
        os.pwrite(self._descriptor, content, 0)
        os.ftruncate(self._descriptor, len(content))
        os.fsync(self._descriptor)

    def remove_unfinished(self) -> bool:
        """Remove the files it can reach. False if some are left to a later run."""
        self._unfinished = [path for path in self._unfinished if not _remove(path)]
        return not self._unfinished


@contextmanager
def exclusive_run(root: Path, outside_of: Collection[Path]) -> Iterator[ExclusiveRun]:
    """Lock the Project at `root`, and remove what killed runs on it left behind.

    Only runs with the same cache directory exclude each other. Raises AlreadyRunning,
    and OSError also if the cache is inside one of the directories in `outside_of`.
    """
    cache = cache_directory(outside_of)
    _remove_private_leftovers(cache)
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
    lock_file = cache / f"backup-{key}{_LOCK}"
    prefix = f"backup-{key}-"
    descriptor = _lock(lock_file)
    run = ExclusiveRun(descriptor)
    try:
        for path in cache.iterdir():
            # Nobody else can be using them, because this run has the lock.
            if path.name.startswith(prefix):
                shutil.rmtree(path, ignore_errors=True)
        run.remove_unfinished()
        run.save()
        with _temporary_directory(cache, prefix) as directory:
            run.directory = directory
            yield run
    finally:
        with suppress(OSError):  # The Archive may be complete by now.
            if run.remove_unfinished():
                lock_file.unlink(missing_ok=True)
            else:
                run.save()
        os.close(descriptor)


@contextmanager
def private_directory(outside_of: Collection[Path] = ()) -> Iterator[Path]:
    """An empty directory only the user can read, removed afterwards.

    Also removes those of runs that were killed. Raises OSError, also if the cache is
    inside one of the directories in `outside_of`.
    """
    cache = cache_directory(outside_of)
    _remove_private_leftovers(cache)
    while True:
        name = f"{_PRIVATE}{secrets.token_hex(_PRIVATE_DIGITS // 2)}"
        lock_file = cache / f"{name}{_LOCK}"
        try:
            descriptor = _lock(lock_file)
            break
        except AlreadyRunning:
            continue  # Another run takes the new file for a leftover, and removes it.
    try:
        with _temporary_directory(cache, f"{name}-") as directory:
            yield directory
    finally:
        with suppress(OSError):  # The next run removes it.
            lock_file.unlink(missing_ok=True)
        os.close(descriptor)


def _remove_private_leftovers(cache: Path) -> None:
    """Remove what `private_directory` left behind in runs that were killed."""
    found: dict[str, list[Path]] = {}
    for path in cache.iterdir():
        match = _LEFTOVER.fullmatch(path.name)
        if match is not None:
            found.setdefault(match[1], []).append(path)
    for name, paths in found.items():
        lock_file = cache / f"{name}{_LOCK}"
        with suppress(AlreadyRunning, OSError):
            descriptor = _lock(lock_file)
            for path in paths:
                if path != lock_file:
                    shutil.rmtree(path, ignore_errors=True)
            lock_file.unlink(missing_ok=True)
            os.close(descriptor)


@contextmanager
def _temporary_directory(cache: Path, prefix: str) -> Iterator[Path]:
    with TemporaryDirectory(
        dir=cache, prefix=prefix, ignore_cleanup_errors=True
    ) as path:
        yield Path(path)


def _lock(path: Path) -> int:
    while True:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # The run that had the lock before may have removed the file.
            if _is_same_file(descriptor, path):
                return descriptor
        except BlockingIOError as exc:
            process = _read(descriptor)["process"]
            os.close(descriptor)
            who = f" (process {process})" if process else ""
            stop = f", or stop it with `kill {process}`" if process else ""
            raise AlreadyRunning(
                f"another backup of this Project is running{who}. Wait until it has "
                f"finished{stop}, and try again"
            ) from exc
        except BaseException as exc:
            os.close(descriptor)
            if isinstance(exc, OSError):
                raise OSError(
                    f"can't lock {path}: {exc.strerror}. Set XDG_CACHE_HOME to a "
                    "directory on a local disk"
                ) from exc
            raise
        os.close(descriptor)


def _is_same_file(descriptor: int, path: Path) -> bool:
    try:
        return os.path.samestat(os.fstat(descriptor), os.lstat(path))
    except FileNotFoundError:
        return False


def _read(descriptor: int) -> dict:
    """The content of a lock file. It may be new, or written to at this moment."""
    size = os.fstat(descriptor).st_size
    try:
        content = os.pread(descriptor, size, 0).decode()
        return json.JSONDecoder().raw_decode(content)[0]
    except ValueError:
        return {"process": None, "unfinished": []}


def _remove(path: Path) -> bool:
    """Remove a file. False if that isn't possible now, as on an unmounted drive."""
    try:
        if not path.parent.is_dir():
            return False
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True
