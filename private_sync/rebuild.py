"""Rebuild the git repository of a Project from an Archive.

The Archive may come from anyone, so git runs with `isolated`, and the new repository
gets only settings that can't make git run a program.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive_reader import check_space
from private_sync.checked_archive import CheckedArchive
from private_sync.git_history import GitRecord, Head, packed_refs, read_refs
from private_sync.git_status import GitError, run_git
from private_sync.object_files import OBJECTS, PACKED_REFS, SHALLOW
from private_sync.paths import display_path
from private_sync.saved_state import GIT_DIRECTORY
from private_sync.state_restorer import SetAside, restore_settings, restore_stashes


@dataclass
class RebuiltRepository:
    """A repository made from an Archive. `problems` are parts that git refused, and
    `set_aside` are settings and hooks that have no effect in it."""

    directory: Path
    record: GitRecord
    set_aside: SetAside
    problems: list[str] = field(default_factory=list)


def rebuild_repository(archive: CheckedArchive, directory: Path) -> RebuiltRepository:
    """Make a bare repository with the history, stashes and settings of an Archive.

    `directory` must not exist, but the one above it must. The refs in
    `GitRecord.extra_refs` stay. Removes the bundle from the unpacked Archive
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
        if record.is_incomplete:
            _place_objects(archive.root / GIT_DIRECTORY, record, directory)
    else:
        assert manifest.saved_bundle is not None
        check_space(directory.parent, manifest.saved_bundle.size)
        bundle = archive.root / manifest.bundle
        options = ("--quiet", "--mirror", "--origin=origin", "--template=")
        parent = directory.parent
        run_git(
            parent, "clone", *options, str(bundle), str(directory),
            isolated=True, allow_files=True,
        )  # fmt: skip
        run_git(directory, "config", "--remove-section", "remote.origin", isolated=True)
        bundle.unlink()

    set_head(directory, record.head)
    for name, target in sorted(record.symbolic_refs.items()):
        run_git(directory, "symbolic-ref", name, target, isolated=True)
    _check_refs(directory, record)
    restore_stashes(directory, record.stashes)
    set_aside, problems = restore_settings(
        archive.root / GIT_DIRECTORY, record, directory
    )
    return RebuiltRepository(directory, record, set_aside, problems)


def _place_objects(files: Path, record: GitRecord, directory: Path) -> None:
    """Move the files of a shallow or partial clone into a new repository.

    `parse_manifest` has made sure of their names, and git reads them as data only.
    """
    for dirpath, _, filenames in os.walk(files / OBJECTS):
        into = directory / OBJECTS / os.path.relpath(dirpath, files / OBJECTS)
        into.mkdir(exist_ok=True)
        for name in filenames:
            os.replace(os.path.join(dirpath, name), into / name)
    if record.is_shallow:
        os.replace(files / SHALLOW, directory / SHALLOW)
    # RESTORE.md uses this file, so it has to be right.
    if (files / PACKED_REFS).read_bytes() != packed_refs(record):
        raise GitError("the list of refs isn't that in the manifest")
    os.replace(files / PACKED_REFS, directory / PACKED_REFS)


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
    needed = {head.commit for head in heads if head.commit is not None}
    commits = sorted(needed | {stash.commit for stash in record.stashes})
    answers = run_git(
        directory,
        "cat-file",
        "--batch-check=%(objecttype)",
        stdin="".join(f"{commit}\n" for commit in commits).encode(),
        isolated=True,
    )
    for commit, answer in zip(commits, answers.splitlines(), strict=True):
        if answer != "commit":
            raise GitError(
                f"the history lacks {commit}, which was checked out or stashed"
            )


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
