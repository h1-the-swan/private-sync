"""Names of dependencies, build output and caches that are Ignored by default."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from fnmatch import translate

_DIRECTORY_PATTERNS = (
    "node_modules",
    "__pycache__",
    ".cache",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "dist",
    "build",
)

# These are also ordinary names, so they count only with a `pyvenv.cfg` inside.
_VIRTUALENV_PATTERNS = (".venv*", "venv", "env")

# The build output of Maven and Cargo, which counts only beside one of their files.
_BUILD_OUTPUT = "target"
_BUILD_FILES = ("pom.xml", "Cargo.toml")

_FILE_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.pyd",
    "*.so",
    "*.dylib",
    ".DS_Store",
    "Thumbs.db",
    "*.swp",
    "*.swo",
)

# See https://bford.info/cachedir/
_CACHE_TAG = "CACHEDIR.TAG"
_CACHE_TAG_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"


def _matcher(patterns: Iterable[str]) -> Callable[[str], str | None]:
    """A function that returns the first of `patterns` that matches a name."""
    compiled = [(pattern, re.compile(translate(pattern))) for pattern in patterns]
    any_pattern = re.compile("|".join(translate(pattern) for pattern in patterns))

    def match(name: str) -> str | None:
        if any_pattern.match(name) is None:
            return None
        return next(pattern for pattern, regex in compiled if regex.match(name))

    return match


_match_directory = _matcher(_DIRECTORY_PATTERNS)
_match_virtualenv = _matcher(_VIRTUALENV_PATTERNS)
_match_file = _matcher(_FILE_PATTERNS)


def _has_valid_cache_tag(directory: str) -> bool:
    tag = os.path.join(directory, _CACHE_TAG)
    if os.path.islink(tag) or not os.path.isfile(tag):
        return False
    try:
        with open(tag, "rb") as file:
            return file.read(len(_CACHE_TAG_SIGNATURE)) == _CACHE_TAG_SIGNATURE
    except OSError:
        return False


def _is_beside_build_file(directory: str) -> bool:
    parent = os.path.dirname(directory)
    return any(os.path.isfile(os.path.join(parent, name)) for name in _BUILD_FILES)


def built_in_reason(pattern: str) -> str:
    """Why a built-in ignore leaves something out, for people, without the pattern."""
    if pattern == _BUILD_OUTPUT:
        return f"built-in ignore for a directory beside a {' or '.join(_BUILD_FILES)}"
    return "built-in ignore"


def is_built_in_pattern(pattern: str) -> bool:
    """Whether a line of the old ignore file isn't needed any more.

    `target` isn't among them, because the line also applied without a build file.
    """
    return pattern in (*_DIRECTORY_PATTERNS, *_VIRTUALENV_PATTERNS, *_FILE_PATTERNS)


def ignored_directory(directory: str) -> str | None:
    """The built-in ignore that matches a directory, or None.

    `directory` is a path with that of its parent, where some look for a file.
    """
    name = os.path.basename(directory)
    pattern = _match_directory(name)
    if pattern is not None:
        return pattern
    pattern = _match_virtualenv(name)
    if pattern is not None and os.path.isfile(os.path.join(directory, "pyvenv.cfg")):
        return pattern
    if name == _BUILD_OUTPUT and _is_beside_build_file(directory):
        return _BUILD_OUTPUT
    return _CACHE_TAG if _has_valid_cache_tag(directory) else None


def ignored_file(name: str) -> str | None:
    """The built-in ignore that matches a file name, or None."""
    return _match_file(name)
