from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from fnmatch import fnmatch
from pathlib import Path

from private_sync.defaults import DEFAULT_IGNORE_DIR_PATTERNS

logger = logging.getLogger(__name__)


def _matches_pattern(name: str, rel_path: str, patterns: Iterable[str]) -> str | None:
    for pattern in patterns:
        normalized = pattern.rstrip("/")
        if fnmatch(name, normalized) or fnmatch(rel_path, normalized):
            return pattern
    return None


def is_repo(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


def discover_repos(source: Path) -> list[Path]:
    """Find git repositories under a Repos Root, stopping at the first `.git`.

    A directory containing `.git` is not searched further, because repositories nested
    inside it belong to its Project. Directories matching DEFAULT_IGNORE_DIR_PATTERNS
    are not searched either, which skips vendored repositories under `node_modules` and
    the like. A child is checked for `.git` before the patterns are applied, so a
    repository named e.g. `build` is still found.
    """
    if is_repo(source):
        raise ValueError(
            f"Repos Root is itself a git repository: {source}. "
            "Run without --multi-project to back it up as one Project."
        )

    def warn_unreadable(error: OSError) -> None:
        logger.warning(f"Skipping unreadable directory during discovery: {error}")

    repos: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(source, onerror=warn_unreadable):
        descend: list[str] = []
        for name in dirnames:
            child = Path(dirpath) / name
            if is_repo(child):
                repos.append(child)
            elif _matches_pattern(name, name, DEFAULT_IGNORE_DIR_PATTERNS) is None:
                descend.append(name)
        dirnames[:] = descend

    # A symlink to a repository would otherwise list it twice.
    unique: dict[Path, Path] = {}
    for repo in sorted(repos):
        unique.setdefault(repo.resolve(), repo)
    return sorted(unique.values())
