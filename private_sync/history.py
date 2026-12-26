"""Ask git about the history of a Project, over all its Checkouts."""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

from private_sync.git_status import index_entries, run_git


def count_unpushed_commits(git_directory: Path) -> int:
    """Count the commits of branches, tags and every HEAD that are on no remote.

    Only remote-tracking refs show what is on a remote. Stashes don't count, though they
    are saved. Raises GitError.
    """
    count = run_git(
        git_directory,
        "rev-list",
        "--count",
        "--branches",
        "--tags",
        # Without its refs, --all stands for the HEAD of every Checkout.
        "--exclude=refs/*",
        "--all",
        "--not",
        "--remotes",
    )
    return int(count)


def estimate_history_size(git_directory: Path, leave_out: Collection[Path] = ()) -> int:
    """Estimated bytes for all refs and stashes, and the HEAD and staged content of
    every Checkout. Raises GitError.

    The git directory of a shallow or partial clone is measured instead, because a
    bundle can't represent it. `leave_out` is as for `directory_size`.
    """
    if is_incomplete_clone(git_directory):
        return directory_size(git_directory, leave_out)
    stashes = run_git(git_directory, "rev-list", "-g", "--ignore-missing", "refs/stash")
    indexed, staged = ["--indexed-objects"], ""
    directories = [git_directory, *(git_directory / "worktrees").glob("*")]
    if any(map(_has_sparse_index, directories)):
        # git would write objects into the repository to expand such an index.
        names = {
            entry.object_id
            for directory in directories
            if (directory / "index").exists()
            for entry in index_entries(directory)
            if not entry.is_submodule
        }
        indexed, staged = [], "".join(f"{name}\n" for name in sorted(names))
    # --all and --indexed-objects cover the HEAD and index of every Checkout.
    size = run_git(
        git_directory,
        "rev-list",
        "--disk-usage",
        "--objects",
        "--use-bitmap-index",
        "--all",
        *indexed,
        "--stdin",
        stdin=(stashes + staged).encode(),
    )
    return int(size)


def _has_sparse_index(git_directory: Path) -> bool:
    """Whether the index of a Checkout may have whole directories as entries."""
    try:
        # The name of the extension that such an index has.
        return b"sdir" in (git_directory / "index").read_bytes()
    except OSError:
        return False


def is_incomplete_clone(git_directory: Path) -> bool:
    """Whether this is a shallow or partial clone, which lacks some objects."""
    if (git_directory / "shallow").exists():
        return True
    return any((git_directory / "objects" / "pack").glob("*.promisor"))


def directory_size(directory: Path, leave_out: Collection[Path] = ()) -> int:
    """The size of all files below a directory, leaving out any that can't be read.

    Directories in `leave_out` aren't searched, such as worktrees kept inside a bare
    repository.
    """
    skipped = {str(path) for path in leave_out}
    total = 0
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [
            name for name in dirnames if os.path.join(dirpath, name) not in skipped
        ]
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    return total
