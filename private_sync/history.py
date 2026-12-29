"""Ask git about the history of a Project, over all its Checkouts."""

from __future__ import annotations

import os
from collections.abc import Collection
from enum import StrEnum
from pathlib import Path

from private_sync.git_history import GitRecord
from private_sync.git_status import GitError, index_entries, run_git
from private_sync.object_files import (
    MAY_LACK_OBJECTS,
    find_object_files,
    object_directories,
)
from private_sync.saved_state import git_directories
from private_sync.unpushed_history import (
    REMOTES,
    find_pushed,
    not_on,
    tracked_remotes,
    without_trees,
)


class HistoryForm(StrEnum):
    """How an Archive holds the history. The values are used in the JSON output."""

    BUNDLE = "bundle"
    # Of a shallow or partial clone, which a bundle can't represent.
    OBJECT_FILES = "object-files"
    # With only the commits that are on no remote, because the user asked for that.
    UNPUSHED_COMMITS = "unpushed-commits"
    # The same for a nested repository, with what a restore needs to make a repository
    # of them without the remote.
    UNPUSHED_OBJECTS = "unpushed-objects"
    # Of a repository that git can't use, with everything else in it.
    GIT_DIRECTORY = "git-directory"


# Options of `git rev-list` for the Unpushed Commits.
TIPS_ON_NO_REMOTE = (
    "--branches",
    "--tags",
    # Without its refs, --all stands for the HEAD of every Checkout.
    "--exclude=refs/*",
    "--all",
    "--not",
    "--remotes",
)

_ONLY_UNPUSHED = (HistoryForm.UNPUSHED_COMMITS, HistoryForm.UNPUSHED_OBJECTS)


def history_form(
    record: GitRecord, *, only_unpushed: bool = False, is_nested: bool = False
) -> HistoryForm:
    """`only_unpushed` has an effect only if the rest can be had from a remote. For a
    nested repository that is always asked for."""
    has_remote = bool(tracked_remotes(record.refs, record.remotes))
    if is_nested and has_remote:
        return HistoryForm.UNPUSHED_OBJECTS
    if record.is_incomplete:
        return HistoryForm.OBJECT_FILES
    if only_unpushed and has_remote:
        return HistoryForm.UNPUSHED_COMMITS
    return HistoryForm.BUNDLE


def count_unpushed_commits(git_directory: Path) -> int:
    """Count the commits of branches, tags and every HEAD that are on no remote.

    Only remote-tracking refs show what is on a remote. Stashes don't count, though they
    are saved. Raises GitError.
    """
    count = run_git(
        git_directory,
        "--no-replace-objects",
        "rev-list",
        "--count",
        *TIPS_ON_NO_REMOTE,
    )
    return int(count)


def has_only_pushed_content(
    git_directory: Path, record: GitRecord, form: HistoryForm
) -> bool:
    """Whether all refs of a nested repository are on a remote, and it has no stashes.

    This takes much less time than the other functions, and most clones are like this.
    Raises GitError.
    """
    if form is not HistoryForm.UNPUSHED_OBJECTS or _may_have_stashes(git_directory):
        return False
    remotes = tracked_remotes(record.refs, record.remotes)
    prefixes = tuple(f"{REMOTES}{name}/" for name in remotes)
    pushed = {of for name, of in record.refs.items() if name.startswith(prefixes)}
    tips = {*record.refs.values(), *record.heads} - pushed
    return not tips or not find_pushed(git_directory, tips, not_on(remotes))[0]


def _may_have_stashes(git_directory: Path) -> bool:
    # Only with "reftable" are the logs of refs elsewhere.
    places = ("logs/refs/stash", "refs/stash", "reftable")
    return any(_may_exist(git_directory / name) for name in places)


def _may_exist(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:  # A directory above it can't be read.
        return True


def estimate_history_size(
    git_directory: Path, record: GitRecord, form: HistoryForm
) -> tuple[int, GitError | None]:
    """Estimated bytes for all refs and stashes, and the HEAD and staged content of
    every Checkout.

    Raises GitError if git can't find all commits and what they hold. If it is only an
    index that it can't read, or staged content, that error is part of the result.
    """
    error = None
    try:
        size = _size_of_objects(git_directory, record, form, with_index=True)
    except GitError as exc:
        error = exc
        size = _size_of_objects(git_directory, record, form, with_index=False)
    if form is HistoryForm.OBJECT_FILES:
        directories = object_directories(git_directory)
        size = sum(file.size for file in find_object_files(directories))
    return size, error


def _size_of_objects(
    git_directory: Path, record: GitRecord, form: HistoryForm, *, with_index: bool
) -> int:
    """The size that git needs for each object that is saved, once for each."""
    stashes = run_git(git_directory, "rev-list", "-g", "--ignore-missing", "refs/stash")
    indexed, staged = ["--indexed-objects"], ""
    directories = git_directories(git_directory).values()
    if not with_index:
        indexed = []
    elif any(map(_has_sparse_index, directories)):
        # git would write objects into the repository to expand such an index.
        names = {
            entry.object_id
            for directory in directories
            if (directory / "index").exists()
            for entry in index_entries(directory)
            if not entry.is_submodule
        }
        indexed, staged = [], "".join(f"{name}\n" for name in sorted(names))
    options, settings = ["--use-bitmap-index"], {}
    if form is HistoryForm.OBJECT_FILES or (
        form is HistoryForm.UNPUSHED_OBJECTS and record.is_partial
    ):
        options, settings = ["--missing=allow-promisor"], MAY_LACK_OBJECTS
    everything, but, of_nested = ["--all"], [], ""
    if form in _ONLY_UNPUSHED:
        but = not_on(tracked_remotes(record.refs, record.remotes))
    if form is HistoryForm.UNPUSHED_OBJECTS:
        tips = {*record.refs.values(), *record.heads, *stashes.split()}
        unpushed, pushed = find_pushed(git_directory, tips, but)
        pushed |= record.heads - unpushed
        # Not the tags themselves, of which any clone has many. Staged content is mostly
        # the same as that of the commits that are checked out.
        everything = []
        without = without_trees(git_directory, pushed, is_partial=record.is_partial)
        names = [*unpushed, *without]
        of_nested = "".join(f"{name}\n" for name in sorted(names))
    # These cover the HEAD and index of every Checkout.
    size = run_git(
        git_directory,
        "rev-list",
        "--disk-usage",
        "--objects",
        *options,
        *everything,
        *indexed,
        "--stdin",
        *but,
        stdin=(stashes + staged + of_nested).encode(),
        settings=settings,
    )
    return int(size)


def _has_sparse_index(git_directory: Path) -> bool:
    """Whether the index of a Checkout may have whole directories as entries."""
    try:
        # The name of the extension that such an index has.
        return b"sdir" in (git_directory / "index").read_bytes()
    except OSError:
        return False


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
