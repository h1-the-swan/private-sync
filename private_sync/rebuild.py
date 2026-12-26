"""Rebuild the git repository of a Project from an Archive.

The Archive may come from anyone, so git runs with `isolated`, and the new repository
gets only settings that can't make git run a program.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive_reader import check_space
from private_sync.checked_archive import CheckedArchive
from private_sync.git_history import GitRecord, Head, read_refs
from private_sync.git_status import GitError, run_git
from private_sync.paths import display_path

# What `git fsck` prints about an object that is all there, but breaks a rule of git's
# format. Old programs made such objects, and they are in the history of some projects.
_ODD_OBJECT = re.compile(r"(error|warning) in \w+ [0-9a-f]+: |notice: ")
# The parts of its exit code for bad objects, alone and in a pack. Another part stands
# for objects that are missing.
_BAD_OBJECTS = 1 | 4


@dataclass
class RebuiltRepository:
    """A repository made from an Archive. `problems` are parts that git refused."""

    directory: Path
    record: GitRecord
    problems: list[str] = field(default_factory=list)


def rebuild_repository(archive: CheckedArchive, directory: Path) -> RebuiltRepository:
    """Make a bare repository with the whole history of an Archive.

    `directory` must not exist, but the one above it must. The commit of a detached HEAD
    stays under the ref in `Head.saved_as`. Removes the bundle from the unpacked Archive
    to save space. Raises GitError, also if the refs aren't those in the manifest.
    """
    manifest = archive.manifest
    record = manifest.git
    assert record is not None
    if manifest.bundle is None:
        directory.mkdir()
        options = ("--quiet", "--bare", "--template=")
        object_format = f"--object-format={record.object_format}"
        run_git(directory, "init", *options, object_format, isolated=True)
    else:
        assert manifest.saved_bundle is not None
        check_space(directory.parent, manifest.saved_bundle.size)
        bundle = archive.root / manifest.bundle
        options = ("--quiet", "--mirror", "--origin=origin", "--template=")
        parent = directory.parent
        run_git(
            parent, "clone", *options, str(bundle), str(directory), isolated=True
        )  # fmt: skip
        run_git(directory, "config", "--remove-section", "remote.origin", isolated=True)
        bundle.unlink()

    repository = RebuiltRepository(directory, record)
    set_head(directory, record.head)
    for name, target in sorted(record.symbolic_refs.items()):
        run_git(directory, "symbolic-ref", name, target, isolated=True)
    _check_refs(directory, record)
    for name, url in sorted(record.remotes.items()):
        try:
            run_git(directory, "remote", "add", "--", name, url, isolated=True)
        except GitError as exc:
            what = f"the remote {display_path(name)} isn't set up"
            repository.problems.append(f"{what}: {exc}")
    return repository


def set_head(directory: Path, head: Head) -> None:
    if head.branch is not None:
        run_git(directory, "symbolic-ref", "HEAD", head.branch, isolated=True)
    else:
        assert head.commit is not None
        run_git(
            directory, "update-ref", "--no-deref", "HEAD", head.commit, isolated=True
        )


def _check_refs(directory: Path, record: GitRecord) -> None:
    refs, symbolic_refs = read_refs(directory, isolated=True)
    expected = record.refs | record.extra_refs | record.symbolic_refs
    found = refs | symbolic_refs
    wrong = sorted(
        name
        for name in expected.keys() | found.keys()
        if expected.get(name) != found.get(name)
    )
    if wrong:
        more = f" and {len(wrong) - 5:,} more" if len(wrong) > 5 else ""
        raise GitError(
            "the refs in the history aren't those in the manifest: "
            + ", ".join(map(display_path, wrong[:5]))
            + more
        )
    heads = [record.head, *record.worktree_heads.values()]
    commits = sorted({head.commit for head in heads if head.commit is not None})
    answers = run_git(
        directory,
        "cat-file",
        "--batch-check=%(objecttype)",
        stdin="".join(f"{commit}\n" for commit in commits).encode(),
        isolated=True,
    )
    for commit, answer in zip(commits, answers.splitlines(), strict=True):
        if answer != "commit":
            raise GitError(f"the history lacks {commit}, which was checked out")


def check_objects(directory: Path) -> str | None:
    """Run `git fsck` on a rebuilt repository. Raises GitError if something is damaged.

    Returns what git says about objects that are whole but break a rule of its format.
    """
    try:
        run_git(
            directory, "fsck", "--full", "--no-dangling", "--no-progress", isolated=True
        )
    except GitError as exc:
        is_whole = exc.exit_code is not None and not exc.exit_code & ~_BAD_OBJECTS
        if is_whole and all(map(_ODD_OBJECT.match, exc.output.splitlines())):
            return exc.output
        raise
    return None


def link_worktree(repository: Path, name: str, place: Path, head: Head) -> None:
    """Make `place`, an empty directory, a worktree that git knows by `name`.

    `git worktree add` would choose the name itself. The files are described in
    gitrepository-layout(5).
    """
    record = repository / "worktrees" / name
    record.parent.mkdir(exist_ok=True)
    record.mkdir()
    content = f"ref: {head.branch}" if head.branch is not None else head.commit
    assert content is not None
    for path, line in (
        (record / "HEAD", content),
        (record / "commondir", "../.."),
        (record / "gitdir", str(place / ".git")),
        (place / ".git", f"gitdir: {record}"),
    ):
        path.write_bytes(os.fsencode(line) + b"\n")


def check_out(place: Path, head: Head) -> None:
    """Fill the index and the empty directory of a Checkout from its commit."""
    if head.commit is not None:
        run_git(place, "read-tree", "--reset", "-u", "HEAD", isolated=True)
