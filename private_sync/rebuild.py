"""Rebuild the git repository of a Project from an Archive.

The Archive may come from anyone, so git runs with `isolated`, and the new repository
gets only settings that can't make git run a program.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from pathlib import Path

from private_sync.archive_reader import ArchiveError, check_space
from private_sync.checked_archive import CheckedArchive
from private_sync.git_history import GitRecord, Head, packed_refs, read_refs
from private_sync.git_status import GitError, run_git
from private_sync.object_files import (
    OBJECTS,
    PACKED_REFS,
    SHALLOW,
    borrow_objects,
    object_directories,
)
from private_sync.paths import display_path
from private_sync.saved_state import GIT_DIRECTORY
from private_sync.state_restorer import SetAside, restore_settings, restore_stashes
from private_sync.unpushed_history import (
    BundleHeader,
    missing_objects,
    needed_commits,
    read_bundle_header,
)


@dataclass
class RebuiltRepository:
    """A repository made from an Archive. `problems` are parts that git refused, and
    `set_aside` are settings and hooks that have no effect in it. `lacking` maps refs
    that aren't in it to their commits, which were on a remote and aren't any more."""

    directory: Path
    record: GitRecord
    set_aside: SetAside
    problems: list[str] = field(default_factory=list)
    lacking: dict[str, str] = field(default_factory=dict)


class BaseMissing(Exception):
    """An Archive with only the unpushed commits needs others, which aren't there.

    `commits` are those it builds on. `reason` is None if no repository was named.
    """

    def __init__(self, commits: Collection[str], reason: str | None = None) -> None:
        self.commits = sorted(commits)
        self.reason = reason
        super().__init__(
            f"{reason or 'the history needs commits from a remote'}: "
            + ", ".join(self.commits)
        )


def rebuild_repository(
    archive: CheckedArchive,
    directory: Path,
    base: Path | None = None,
    *,
    temporary: bool = False,
) -> RebuiltRepository:
    """Make a bare repository with the history, stashes and settings of an Archive.

    `directory` must not exist, but the one above it must. The refs in
    `GitRecord.extra_refs` stay. Removes the bundle from the unpacked Archive
    to save space. Raises GitError, also if the refs aren't those in the manifest.

    `base` is a repository that has the commits of the remote, for an Archive with only
    those that were on no remote. Raises BaseMissing if it lacks some of them, and
    ArchiveError if it isn't a repository. Their
    objects are copied, unless the result is `temporary`. It then borrows them.
    """
    manifest = archive.manifest
    record = manifest.git
    assert record is not None
    lacking: dict[str, str] = {}
    if record.only_unpushed:
        try:
            lacking = _join(archive, record, directory, base, temporary=temporary)
        except BaseMissing:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        kept = {name: of for name, of in record.refs.items() if name not in lacking}
        targets = record.symbolic_refs
        links = {name: to for name, to in targets.items() if to not in lacking}
        record = replace(record, refs=kept, symbolic_refs=links)
    elif manifest.bundle is None:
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
    return RebuiltRepository(directory, record, set_aside, problems, lacking)


def _join(
    archive: CheckedArchive,
    record: GitRecord,
    directory: Path,
    base: Path | None,
    *,
    temporary: bool,
) -> dict[str, str]:
    """Make a repository from the unpushed commits in an Archive and those in `base`.

    Returns the refs that `base` has no commits for, which are left out.
    """
    manifest = archive.manifest
    bundle = archive.root / manifest.bundle if manifest.bundle is not None else None
    header = read_bundle_header(bundle) if bundle is not None else BundleHeader()
    all_refs = record.refs | record.extra_refs
    needed = needed_commits(all_refs, record.required_refs, header)
    if base is None:
        raise BaseMissing(needed.required)
    try:
        common = run_git(base, "rev-parse", "--git-common-dir").removesuffix("\n")
        found = run_git(base, "rev-parse", "--show-object-format").strip()
    except GitError as exc:
        where = display_path(str(base))
        raise ArchiveError(f"can't read a repository in {where}: {exc}") from exc
    if found != record.object_format:
        message = f"{display_path(str(base))} has another object format"
        raise BaseMissing(needed.required, message)

    directory.mkdir()
    options = ("--quiet", "--bare", "--template=")
    object_format = f"--object-format={record.object_format}"
    run_git(directory, "init", *options, object_format, isolated=True)
    borrow_objects(directory, object_directories(base / common))
    missing = missing_objects(directory, {*needed.required, *needed.optional.values()})
    if missing & needed.required:
        raise BaseMissing(
            missing & needed.required,
            f"{display_path(str(base))} doesn't have all the commits it needs",
        )
    if bundle is not None:
        run_git(directory, "bundle", "unbundle", str(bundle), isolated=True)
        bundle.unlink()
    lacking = {name: of for name, of in needed.optional.items() if of in missing}
    _use_packed_refs(archive.root / GIT_DIRECTORY, record, directory)
    if lacking:
        kept = {name: of for name, of in record.refs.items() if name not in lacking}
        content = packed_refs(replace(record, refs=kept))
        (directory / PACKED_REFS).write_bytes(content)
    if not temporary:
        try:
            run_git(directory, "repack", "-a", "-d", "--quiet", isolated=True)
        except GitError as exc:
            message = f"{display_path(str(base))} lacks a part of its history: {exc}"
            raise BaseMissing(needed.required, message) from exc
        (directory / OBJECTS / "info" / "alternates").unlink()
    return lacking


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
    _use_packed_refs(files, record, directory)


def _use_packed_refs(files: Path, record: GitRecord, directory: Path) -> None:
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
