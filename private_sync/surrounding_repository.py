"""Find the history of a plain directory in the git repository around it.

Such a directory is a Project without any history. What the repository has of it is
worth a note, and doesn't affect a plan.
"""

from __future__ import annotations

import os
from contextlib import suppress
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from private_sync.discovery import is_git_directory, is_repo
from private_sync.git_status import GitError, check_checkout, run_git
from private_sync.history import TIPS_ON_NO_REMOTE

# The path of a directory is taken as it is, whatever characters are in it.
_LITERALLY = ("--literal-pathspecs", "--no-replace-objects")


@dataclass(frozen=True)
class SurroundingRepository:
    """The Checkout at `path` is around a directory that its repository has history of.

    `unpushed_commits` counts the Unpushed Commits that change files in the directory.
    It is None if git can't tell.
    """

    path: Path
    unpushed_commits: int | None


def find_surrounding_repository(directory: Path) -> SurroundingRepository | None:
    """The repository around a plain directory, given by its resolved path.

    None if the repository has neither tracked files in the directory nor a commit that
    touches it, and also if git can't tell, as in a repository that it can't use.
    """
    try:
        checkout = _checkout_around(directory)
        if checkout is None:
            return None
        # With a slash at the end, a file that once had this name doesn't match.
        path = f"{directory.relative_to(checkout)}/"
        is_tracked = _has_tracked_files(checkout, path)
        try:
            unpushed = _count_unpushed_commits(checkout, path)
        except GitError:
            unpushed = None
        if (
            is_tracked
            or unpushed
            or _has_commits(checkout, path, on_branches=unpushed is None)
        ):
            return SurroundingRepository(checkout, unpushed)
    except (GitError, OSError):
        pass
    return None


def _checkout_around(directory: Path) -> Path | None:
    """The top of the nearest Checkout. Raises GitError if git can't use it.

    The other Checkouts of the repository aren't looked at, because one of them may be
    on a drive that no longer responds.
    """
    for parent in directory.parents:
        if is_repo(parent):
            if not _is_bare_by_mistake(parent):
                check_checkout(parent)
            return parent
        if is_git_directory(parent):
            return None  # Such as the hooks of a repository, which have no history.
    return None


def _is_bare_by_mistake(checkout: Path) -> bool:
    """Whether `core.bare` is set although this is a main checkout with an index, as
    `resolve_project` sees it."""
    dot_git = checkout / ".git"
    if (
        os.path.basename(os.path.realpath(dot_git)) != ".git"
        or not (dot_git / "index").exists()
    ):
        return False
    options = ("--is-bare-repository", "--git-dir")
    # git names it like this only if it didn't skip it for one further up.
    return run_git(checkout, "rev-parse", *options) == "true\n.git\n"


def _has_tracked_files(checkout: Path, path: str) -> bool:
    """Whether the current commit or the index has a file below a path.

    The history may still have some if git can't read either of them.
    """
    with suppress(GitError):
        if run_git(checkout, *_LITERALLY, "ls-tree", "-z", "HEAD", "--", path):
            return True
    # git expands a sparse index, and may write tree objects for that, if it isn't told
    # otherwise or is asked about a single path. git before 2.35 doesn't know the
    # option, and then only commits count.
    settings = {"sparse.expectFilesOutsideOfPatterns": "true"}
    with suppress(GitError):
        listed = run_git(checkout, "ls-files", "-z", "--sparse", settings=settings)
        return listed.startswith(path) or f"\0{path}" in listed
    return False


def _has_commits(checkout: Path, path: str, *, on_branches: bool) -> bool:
    """Whether any ref or HEAD leads to a commit that touches the path.

    If none does, git goes through the whole history to find out. So without
    `on_branches`, those that `_count_unpushed_commits` has covered are left out.
    """
    tips = ("--all",)
    if not on_branches:
        tips = ("--exclude=refs/heads/*", "--exclude=refs/tags/*", "--glob=refs/*")
    found = run_git(
        checkout, *_LITERALLY, "rev-list", "--full-history", "-1", *tips, "--", path
    )
    return bool(found)


def _count_unpushed_commits(checkout: Path, path: str) -> int:
    """Count the Unpushed Commits that change something below a path.

    A merge counts only if its content differs from that of all its parents. Otherwise
    it only brings together what other commits changed.
    """
    listed = run_git(
        checkout, *_LITERALLY, "rev-list", "--full-history", "--format=%H %P",
        *TIPS_ON_NO_REMOTE, "--", path,
    )  # fmt: skip
    commits = [
        line.split() for line in listed.splitlines() if not line.startswith("commit ")
    ]
    merges = {commit for commit, *parents in commits if len(parents) > 1}
    if not merges:
        return len(commits)
    changed = run_git(
        checkout, *_LITERALLY, "diff-tree", "--stdin", "-r", "-c", "--name-only", "-z",
        "--", path, stdin="".join(f"{commit}\n" for commit in merges).encode(),
    )  # fmt: skip
    # Each merge is named, followed by the paths that differ from all its parents.
    names = [name for name in changed.split("\0") if name]
    with_changes = sum(
        name in merges and following not in merges
        for name, following in pairwise(names)
    )
    return len(commits) - len(merges) + with_changes
