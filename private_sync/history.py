"""Estimate how much a Project's git history adds to a backup."""

from __future__ import annotations

import os
from pathlib import Path

from private_sync.git_status import run_git


def estimate_history_size(checkout: Path) -> int:
    """Estimated bytes for all refs, stashes and staged content. Raises GitError.

    The git directory of a shallow or partial clone is measured instead, because a
    bundle can't represent it.
    """
    git_directory = checkout / run_git(
        checkout, "rev-parse", "--git-common-dir"
    ).removesuffix("\n")
    if _is_incomplete_clone(git_directory):
        return directory_size(git_directory)
    stashes = run_git(checkout, "stash", "list", "--format=%H").split()
    size = run_git(
        checkout,
        "rev-list",
        "--disk-usage",
        "--objects",
        "--use-bitmap-index",
        "--all",
        "--indexed-objects",
        "--stdin",
        stdin="".join(f"{stash}\n" for stash in stashes).encode(),
    )
    return int(size)


def _is_incomplete_clone(git_directory: Path) -> bool:
    if (git_directory / "shallow").exists():
        return True
    return any((git_directory / "objects" / "pack").glob("*.promisor"))


def directory_size(directory: Path) -> int:
    """The size of all files below a directory, leaving out any that can't be read."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(directory):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    return total
