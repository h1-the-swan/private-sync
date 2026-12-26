"""Where private-sync keeps its config and its temporary files."""

from __future__ import annotations

import os
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

_NAME = "private-sync"


def config_file() -> Path:
    return _base("XDG_CONFIG_HOME", ".config") / _NAME / "config.toml"


def cache_directory(outside_of: Collection[Path] = ()) -> Path:
    """The directory for everything temporary, created if needed.

    Raises OSError, also if it is inside one of the directories in `outside_of`.
    """
    parent = _base("XDG_CACHE_HOME", ".cache") / _NAME
    for directory in outside_of:
        if parent.resolve().is_relative_to(directory):
            raise OSError(
                f"the directory for temporary files, {parent}, is inside {directory}, "
                "where nothing may be written. Set XDG_CACHE_HOME to another place"
            )
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return parent


@contextmanager
def private_directory(
    outside_of: Collection[Path] = (), prefix: str = "run-"
) -> Iterator[Path]:
    """An empty directory only the user can read, removed afterwards.

    It is in the cache directory, and raises OSError like `cache_directory`.
    """
    parent = cache_directory(outside_of)
    with TemporaryDirectory(
        dir=parent, prefix=prefix, ignore_cleanup_errors=True
    ) as path:
        yield Path(path)


def _base(variable: str, default: str) -> Path:
    # The XDG Base Directory Specification says to ignore a relative path.
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else Path.home() / default
