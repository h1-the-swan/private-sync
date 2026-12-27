"""Keep restored files as private as they were, and as executable.

git records only whether a file is executable. The mode of a git directory shows what
its files usually get, so an Archive lists just the files with another mode.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

_NOT_THE_OWNER = 0o077


def umask_of(directory: Path) -> int:
    """What new files usually keep from others, by the mode of a git directory."""
    try:
        return ~directory.stat().st_mode & _NOT_THE_OWNER
    except OSError:
        return 0  # It has no files to restore either.


def usual_mode(umask: int, *, is_executable: bool) -> int:
    """The mode that a file gets from a checkout."""
    return (0o777 if is_executable else 0o666) & ~umask


@contextmanager
def at_most(umask: int) -> Iterator[None]:
    """Give new files no more than this umask allows, nor than that of the user."""
    before = os.umask(_NOT_THE_OWNER)
    os.umask(before | umask)
    try:
        yield
    finally:
        os.umask(before)


def modes_document(modes: Mapping[str, int]) -> bytes:
    """A list for `xargs -0 -n 2 chmod`: a mode and a path, with a NUL after both."""
    lines = (
        f"{stat.S_IMODE(mode):04o}\0{path}\0" for path, mode in sorted(modes.items())
    )
    return os.fsencode("".join(lines))


def read_modes(document: bytes) -> dict[str, int]:
    """The modes in such a list, by path. Raises ValueError."""
    fields = iter(os.fsdecode(document).split("\0")[:-1])
    modes = {}
    for mode, path in zip(fields, fields, strict=True):
        if not re.fullmatch(r"[0-7]{4}", mode):
            raise ValueError("a mode isn't valid")
        # The rest would let others act as the user, or belongs to a directory.
        modes[path] = int(mode, 8) & 0o777
    return modes


def set_mode(path: Path, mode: int) -> None:
    """Set the mode of a regular file, if it is there."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return
    try:
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.fchmod(descriptor, mode)
    finally:
        os.close(descriptor)
