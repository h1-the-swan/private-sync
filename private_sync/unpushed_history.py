"""Archives that have only the commits that are on no remote.

git makes a bundle of those commits. It names the commits they build on, but doesn't
have them, and leaves out refs whose commits are all on a remote. A repository with the
commits of the remote, such as a new clone of it, has to supply the rest.

What is on a remote is known from the remote-tracking refs, as of the last fetch or
push. private-sync never contacts a remote.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.git_status import all_objects, run_git
from private_sync.object_lookup import look_up

REMOTES = "refs/remotes/"


def tracked_remotes(refs: Iterable[str], remotes: Mapping[str, str]) -> list[str]:
    """The remotes that a user can get commits from, and that have remote-tracking refs.

    `remotes` maps their names to URLs.
    """
    refs = list(refs)
    return [
        name
        for name, url in sorted(remotes.items())
        if url and any(ref.startswith(f"{REMOTES}{name}/") for ref in refs)
    ]


def not_on(remotes: Iterable[str]) -> list[str]:
    """Options for `git rev-list` that leave out the commits on these remotes."""
    return ["--not", *(f"--remotes={name}" for name in remotes)]


def find_pushed(
    directory: Path, tips: Iterable[str], but: Iterable[str]
) -> tuple[set[str], set[str]]:
    """The commits that `tips` lead to and that are on no remote, and those on one that
    they build on. `but` is from `not_on`."""
    listed = run_git(
        directory, "--no-replace-objects", "rev-list", "--boundary", "--stdin", *but,
        stdin="".join(f"{name}\n" for name in tips).encode(),
    ).split()  # fmt: skip
    pushed = {name[1:] for name in listed if name.startswith("-")}
    return {name for name in listed if not name.startswith("-")}, pushed


def without_trees(
    directory: Path, commits: Collection[str], *, is_partial: bool
) -> list[str]:
    """Arguments for `git rev-list` that leave out the files of these commits.

    A partial clone can lack the tree of a commit. git doesn't accept the name of such a
    tree, and there is nothing of it to leave out.
    """
    if not is_partial or not commits:
        return [f"^{commit}^{{tree}}" for commit in sorted(commits)]
    listed = run_git(
        directory, "--no-replace-objects", "rev-list", "--no-walk", "--format=%T",
        "--stdin", stdin="".join(f"{name}\n" for name in sorted(commits)).encode(),
    ).splitlines()  # fmt: skip
    # Before each tree is a line with the commit.
    trees = {line for line in listed if not line.startswith("commit ")}
    return [f"^{tree}" for tree in sorted(trees & all_objects(directory))]


@dataclass
class BundleHeader:
    """What a bundle says about itself: the refs in it with their object ids, and the
    commits that it builds on."""

    refs: dict[str, str] = field(default_factory=dict)
    prerequisites: list[str] = field(default_factory=list)


def read_bundle_header(bundle: Path) -> BundleHeader:
    """See gitformat-bundle(5). The bundle may come from anyone."""
    header = BundleHeader()
    with open(bundle, "rb") as file:
        for line in iter(file.readline, b"\n"):
            if not line:
                break
            text = os.fsdecode(line.rstrip(b"\n"))
            if re.match(r"-[0-9a-f]{40,64}(?: |$)", text):
                header.prerequisites.append(text[1:].partition(" ")[0])
            elif match := re.fullmatch(r"([0-9a-f]{40,64}) (refs/.*)", text):
                header.refs[match[2]] = match[1]
    return header


@dataclass
class NeededCommits:
    """What an Archive needs from elsewhere. Without all of `required`, the repository
    can't be rebuilt. `optional` maps refs to commits, without which only those refs
    are lost."""

    required: set[str]
    optional: dict[str, str]


def needed_commits(
    refs: Mapping[str, str], required_refs: Mapping[str, str], header: BundleHeader
) -> NeededCommits:
    """Compare all refs of a repository with those in its bundle.

    `required_refs` are what the Checkouts and stashes can't do without.
    """
    return NeededCommits(
        {
            *header.prerequisites,
            *(of for name, of in required_refs.items() if name not in header.refs),
        },
        {
            name: of
            for name, of in refs.items()
            if name not in header.refs and name not in required_refs
        },
    )


def missing_objects(directory: Path, object_ids: Collection[str]) -> set[str]:
    """Which of these objects a repository doesn't have."""
    ids = sorted(object_ids)
    found = zip(ids, look_up(directory, ids, isolated=True), strict=True)
    return {name for name, item in found if item is None}
