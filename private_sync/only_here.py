"""Find the work in a repository that may exist only on this machine.

These are facts for `preview`. They don't affect a plan, and what git can't tell is left
unknown.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.git_history import GitRecord, read_stashes
from private_sync.git_status import GitError, all_objects, run_git
from private_sync.object_lookup import look_up
from private_sync.plan import Plan
from private_sync.saved_state import REFS_OF_CHECKOUT, git_directories
from private_sync.state_saver import object_names, state_files

_BRANCHES = "refs/heads/"


@dataclass(frozen=True, slots=True)
class UnpushedBranch:
    """A branch with Unpushed Commits. `time` is the date of its latest commit, in
    seconds since 1970."""

    name: str
    time: int


@dataclass
class OnlyHere:
    """What there is to say about a repository beside the number of Unpushed Commits.

    `branches` are those with Unpushed Commits, the latest first. `on_no_branch` counts
    the Unpushed Commits that only a tag or a detached HEAD leads to. `only_in_reflogs`
    counts the commits that nothing but a reflog leads to, so that a backup doesn't save
    them. Each of these, and `stashes`, is None if git can't tell.
    """

    has_remote: bool
    has_commits: bool
    branches: list[UnpushedBranch] | None = field(default_factory=list)
    on_no_branch: int | None = 0
    stashes: int | None = None
    only_in_reflogs: int | None = None


def find_only_here(plan: Plan) -> OnlyHere | None:
    """None for a plain directory, and for a repository that git can't use."""
    git_directory, record = plan.project.git_directory, plan.record
    if git_directory is None or record is None or plan.git_error is not None:
        return None
    found = OnlyHere(bool(record.remotes), bool(record.refs or record.heads))
    if plan.unpushed_commits:
        try:
            times = _unpushed_on_branches(git_directory)
            found.branches = _branches(record, times)
            found.on_no_branch = max(0, plan.unpushed_commits - len(times))
        except GitError:
            found.branches = found.on_no_branch = None
    try:
        stashes = [it.commit for it in read_stashes(git_directory, record.extra)]
        found.stashes = len(stashes)
        found.has_commits = found.has_commits or bool(stashes)
        saved = {*stashes, *_named_by_state(plan, git_directory, record)}
        found.only_in_reflogs = _count_only_in_reflogs(git_directory, saved)
    except GitError:
        pass  # What wasn't found stays unknown.
    return found


def _unpushed_on_branches(git_directory: Path) -> dict[str, int]:
    """The Unpushed Commits that branches lead to, with their dates."""
    listed = run_git(
        git_directory, "--no-replace-objects", "rev-list", "--timestamp", "--branches",
        "--not", "--remotes",
    )  # fmt: skip
    fields = (line.split(" ") for line in listed.splitlines())
    return {commit: int(time) for time, commit in fields}


def _branches(record: GitRecord, times: Mapping[str, int]) -> list[UnpushedBranch]:
    """If the commit that a branch is at is on a remote, so are all those before it."""
    found = [
        UnpushedBranch(name.removeprefix(_BRANCHES), times[commit])
        for name, commit in record.refs.items()
        if name.startswith(_BRANCHES) and commit in times
    ]
    return sorted(found, key=lambda branch: (-branch.time, branch.name))


def _count_only_in_reflogs(git_directory: Path, saved: Collection[str]) -> int:
    """Count the commits of the reflogs of all refs and Checkouts that neither a ref,
    a HEAD nor one of the objects in `saved` leads to."""
    count = run_git(
        git_directory, "--no-replace-objects", "rev-list", "--count", "--reflog",
        "--stdin", "--not", "--all",
        stdin="".join(f"^{name}\n" for name in sorted(saved)).encode(),
    )  # fmt: skip
    return int(count)


def _named_by_state(plan: Plan, git_directory: Path, record: GitRecord) -> set[str]:
    """The objects that a backup saves because the state files of a Checkout name them,
    as `ORIG_HEAD` does, or refs that a linked worktree has for itself."""
    names: set[bytes] = set()
    found: set[str] = set()
    scans = plan.checkouts_by_name
    for worktree, directory in git_directories(git_directory).items():
        for name in state_files(directory, is_included=worktree in scans):
            try:
                names |= object_names(name, (directory / name).read_bytes())
            except OSError:
                continue
        if worktree is not None and _may_have_refs(directory):
            refs = run_git(
                directory, "for-each-ref", "--format=%(objectname)", *REFS_OF_CHECKOUT
            )
            found.update(refs.split())
    wanted = sorted(name.decode() for name in names)
    if record.is_partial and wanted:
        # git would try to fetch an object that isn't here.
        there = all_objects(git_directory)
        wanted = [name for name in wanted if name in there]
    objects = look_up(git_directory, wanted, follow_replacements=False)
    return found | {item.name for item in objects if item is not None}


def _may_have_refs(directory: Path) -> bool:
    """Whether to ask git for the refs of a linked worktree. That takes a while for each
    of them, and most have none."""
    if (directory / "reftable").exists():
        return True
    return any(path.is_file() for path in (directory / "refs").rglob("*"))
