"""Where private-sync keeps its config and its temporary files."""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

_NAME = "private-sync"


def config_file() -> Path:
    return _base("XDG_CONFIG_HOME", ".config") / _NAME / "config.toml"


def cache_place() -> Path:
    return _base("XDG_CACHE_HOME", ".cache") / _NAME


def cache_directory(outside_of: Collection[Path] = ()) -> Path:
    """The directory for everything temporary, created if needed.

    Raises OSError, also if it is inside one of the directories in `outside_of`.
    """
    check_cache_place(outside_of)
    parent = cache_place()
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return parent


def check_cache_place(outside_of: Collection[Path]) -> None:
    """Raise OSError if temporary files would go into one of these directories."""
    parent = cache_place()
    for directory in outside_of:
        if parent.resolve().is_relative_to(directory.resolve()):
            raise OSError(
                f"the directory for temporary files, {parent}, is inside {directory}, "
                "where nothing may be written. Set XDG_CACHE_HOME to another place"
            )


def _base(variable: str, default: str) -> Path:
    # The XDG Base Directory Specification says to ignore a relative path.
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else Path.home() / default
