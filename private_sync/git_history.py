"""Read the refs of a Project, and save their history as a git bundle."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from private_sync.git_status import (
    GitError,
    create_bare_repository,
    remotes_and_promisors,
    run_git,
)
from private_sync.object_files import (
    MAY_LACK_OBJECTS,
    OBJECTS,
    PACKED_REFS,
    SHALLOW,
    borrow_objects,
    copy_object_files,
    is_partial_clone,
    is_shallow_clone,
    object_directories,
)
from private_sync.project import Project
from private_sync.unpushed_history import (
    REMOTES,
    not_on,
    read_bundle_header,
    tracked_remotes,
)

# Where a bundle keeps commits that no ref of the source leads to.
_EXTRA_REFS = "refs/private-sync"
_STASH = "refs/stash"
# What an ExtraRef stands for if it holds staged content.
INDEX = "index"
# What `for-each-ref` and others print about a damaged ref, before they go on.
BROKEN_REF = "ignoring broken ref"
_EMPTY_BUNDLE = "empty bundle"

# What `git fsck` prints about an object that is all there, but breaks a rule of git's
# format. Old programs made such objects, and they are in the history of some projects.
_ODD_OBJECT = re.compile(r"(error|warning) in \w+ [0-9a-f]+: |notice: ")
# The parts of its exit code for bad objects, alone and in a pack. Another part stands
# for objects that are missing.
_BAD_OBJECTS = 1 | 4


@dataclass(frozen=True, slots=True)
class Head:
    """The HEAD of a Checkout.

    `branch` is the full name of a ref, and None if HEAD is detached. `commit` is None
    if the branch has no commits yet. `saved_as` is the ref that holds the commit of a
    detached HEAD in the bundle.
    """

    branch: str | None
    commit: str | None
    saved_as: str | None = None


@dataclass(frozen=True, slots=True)
class Stash:
    """An entry of the stash list, whose text and date are in the reflog of the stash.

    `date` is in seconds, with a time zone as in "1700000000 +0100". `saved_as` is the
    ref that holds the commit in the bundle.
    """

    commit: str
    saved_as: str
    message: str
    name: str
    email: str
    date: str


@dataclass(frozen=True, slots=True)
class ExtraRef:
    """A ref in the bundle for something of one Checkout other than its HEAD.

    `stands_for` is INDEX for a tree with the staged content, the name of a ref that
    only this Checkout has, or None for an object that its state files name.
    """

    saved_as: str
    object_id: str
    stands_for: str | None = None


@dataclass(frozen=True, slots=True)
class KeptRef:
    """A ref that a restore keeps, because the Checkout it is for isn't there.

    `what` it is for is empty for the commit of a detached HEAD.
    """

    name: str
    worktree: str | None
    what: str = ""


class PushedCommits(Enum):
    """What an Archive does with the commits of a repository that are on a remote."""

    INCLUDED = auto()
    # The user asked for that. The bundle builds on some that a restore needs.
    NOT_IN_BUNDLE = auto()
    # Of a nested repository, which an Archive has like a shallow and partial clone.
    NOT_IN_CLONE = auto()


@dataclass
class GitRecord:
    """What git knows about a Project as a whole.

    `refs` maps names to object ids, without symbolic refs and stashes. `symbolic_refs`
    maps names to other names. `worktree_heads` is by git's name for the worktree, and
    includes missing ones. `remotes` maps names to URLs without credentials.

    `is_shallow` and `is_partial` say that the repository is a clone that lacks some of
    the history, so that an Archive has copies of git's own files in place of a bundle.
    `builds_on` names the commits that a restore needs from a remote if `pushed` says
    that they aren't in the bundle.
    `promisors` are the remotes that have the rest of a partial clone.

    `stashes` starts with the newest. `checkout_refs` is by git's name for the worktree,
    with None for the main checkout. `without_secrets` names the settings that lost a
    password or token. `extra` is where the names of refs start that only the bundle
    has. All of these are filled in only if the history is saved.
    """

    object_format: str
    refs: dict[str, str]
    symbolic_refs: dict[str, str]
    head: Head
    worktree_heads: dict[str, Head] = field(default_factory=dict)
    remotes: dict[str, str] = field(default_factory=dict)
    stashes: list[Stash] = field(default_factory=list)
    checkout_refs: dict[str | None, list[ExtraRef]] = field(default_factory=dict)
    without_secrets: list[str] = field(default_factory=list)
    extra: str = _EXTRA_REFS
    is_shallow: bool = False
    is_partial: bool = False
    pushed: PushedCommits = PushedCommits.INCLUDED
    promisors: list[str] = field(default_factory=list)
    builds_on: list[str] = field(default_factory=list)

    def refs_to_keep(self, restored: Collection[str | None]) -> list[KeptRef]:
        """The refs in the bundle for work in Checkouts other than these. The others are
        only of use during a restore."""
        kept = [
            KeptRef(head.saved_as, worktree)
            for worktree, head in sorted(self.worktree_heads.items())
            if head.saved_as is not None and worktree not in restored
        ]
        for worktree, refs in self.checkout_refs.items():
            for ref in [] if worktree in restored else refs:
                what = "staged content" if ref.stands_for == INDEX else "in progress"
                kept.append(KeptRef(ref.saved_as, worktree, what))
        return kept

    @property
    def has_commits(self) -> bool:
        """Whether a ref or a Checkout has any, apart from stashes."""
        return bool(self.refs or self.heads)

    @property
    def heads(self) -> set[str]:
        """The commits that the Checkouts are at."""
        heads = (self.head, *self.worktree_heads.values())
        return {head.commit for head in heads if head.commit is not None}

    @property
    def required_refs(self) -> dict[str, str]:
        """What the Checkouts and stashes are made of, by the ref that keeps it."""
        heads = [self.head, *self.worktree_heads.values()]
        return self.extra_refs | {
            head.branch: head.commit
            for head in heads
            if head.branch is not None and head.commit is not None
        }

    @property
    def only_unpushed(self) -> bool:
        return self.pushed is PushedCommits.NOT_IN_BUNDLE

    @property
    def leaves_out_pushed(self) -> bool:
        return self.pushed is PushedCommits.NOT_IN_CLONE

    @property
    def is_incomplete(self) -> bool:
        return self.is_shallow or self.is_partial

    @property
    def clone_kind(self) -> str:
        """What an incomplete clone is, for people."""
        kinds = {"shallow": self.is_shallow, "partial": self.is_partial}
        return " and ".join(name for name, applies in kinds.items() if applies)

    @property
    def extra_refs(self) -> dict[str, str]:
        """Refs that are only in the bundle, with their object ids."""
        refs = {
            head.saved_as: head.commit
            for head in (self.head, *self.worktree_heads.values())
            if head.saved_as is not None and head.commit is not None
        }
        refs |= {stash.saved_as: stash.commit for stash in self.stashes}
        for of_checkout in self.checkout_refs.values():
            refs |= {ref.saved_as: ref.object_id for ref in of_checkout}
        return refs


def read_refs(
    directory: Path, *, isolated: bool = False
) -> tuple[dict[str, str], dict[str, str]]:
    """The refs with their object ids, and the symbolic refs with their targets.

    Stashes are left out. `isolated` is that of `run_git`. Raises GitError, also if a
    ref is damaged.
    """
    refs: dict[str, str] = {}
    symbolic_refs: dict[str, str] = {}
    output = run_git(
        directory,
        "for-each-ref",
        "--format=%(objectname) %(refname) %(symref)",
        fatal_warning=BROKEN_REF,
        isolated=isolated,
    )
    for line in filter(None, output.split("\n")):
        object_id, name, target = line.split(" ")
        if target:
            symbolic_refs[name] = target
        elif name != _STASH:
            refs[name] = object_id
    return refs, symbolic_refs


def read_git_record(project: Project) -> GitRecord:
    """Raises GitError, also if a ref is damaged."""
    directory = project.git_directory
    assert directory is not None
    refs, symbolic_refs = read_refs(directory)
    extra = _EXTRA_REFS
    while any(name.startswith(f"{extra}/") for name in refs):
        extra += "-more"
    remotes, promisors = remotes_and_promisors(directory)
    return GitRecord(
        object_format=run_git(directory, "rev-parse", "--show-object-format").strip(),
        refs=refs,
        symbolic_refs=symbolic_refs,
        head=_read_head(directory, "HEAD", f"{extra}/head", refs),
        worktree_heads=_read_worktree_heads(project, directory, extra, refs),
        remotes=remotes,
        extra=extra,
        is_shallow=is_shallow_clone(directory),
        is_partial=is_partial_clone(object_directories(directory)),
        promisors=promisors,
    )


def try_git_record(project: Project) -> GitRecord | None:
    """The record, or None for a plain directory and if git can't use the repository.

    `project.git_error` then says why. This doesn't search for lost objects.
    """
    if project.git_directory is None or project.git_error is not None:
        return None
    try:
        return read_git_record(project)
    except GitError as exc:
        project.git_error = exc
        return None


def _read_worktree_heads(
    project: Project, directory: Path, extra: str, refs: Mapping[str, str]
) -> dict[str, Head]:
    names = {item.worktree for item in project.worktrees}
    missing = {item.worktree for item in project.missing}
    heads: dict[str, Head] = {}
    for number, name in enumerate(sorted(filter(None, names | missing)), start=1):
        # The name itself may hold characters that a ref can't.
        saved_as = f"{extra}/worktrees/{number}"
        try:
            place = f"worktrees/{name}/HEAD"
            heads[name] = _read_head(directory, place, saved_as, refs)
        except GitError:
            if name in names:
                raise
    return heads


def _read_head(
    directory: Path, name: str, saved_as: str, refs: Mapping[str, str]
) -> Head:
    branch = _answer(directory, "symbolic-ref", "--quiet", name)
    if branch in refs:
        return Head(branch, refs[branch], None)
    commit = _answer(directory, "rev-parse", "--quiet", "--verify", name)
    if branch is None and commit is None:
        raise GitError(f"can't read {name}")
    return Head(branch, commit, saved_as if branch is None else None)


def _answer(directory: Path, *args: str) -> str | None:
    """What git prints, or None if it exits with 1, which means that there is none."""
    try:
        return run_git(directory, *args).removesuffix("\n")
    except GitError as exc:
        if exc.exit_code == 1:
            return None
        raise


def read_stashes(directory: Path, extra: str) -> list[Stash]:
    """All stash entries, the newest first. Raises GitError.

    Only the newest is a ref. The others are known from its reflog alone, and without a
    reflog there is just the one.
    """
    newest = run_git(directory, "for-each-ref", "--format=%(objectname)", _STASH)
    if not newest:
        return []
    entries = _log(directory, "--walk-reflogs", "%H", "%gn", "%ge", "%gd", "%gs")
    if not entries or entries[0][0] != newest.strip():
        # The ref was set without its reflog.
        entries[:0] = _log(directory, "--no-walk", "%H", "%cn", "%ce", "{%cd}", "%s")
    stashes = []
    for number, (commit, name, email, selector, message) in enumerate(entries):
        date = re.search(r"\{(\d+ [+-]\d{4})\}", selector)
        if date is None:
            raise GitError(f"can't read the date of stash@{{{number}}}")
        saved_as = f"{extra}/stashes/{number}"
        stashes.append(Stash(commit, saved_as, message, name, email, date.group(1)))
    return stashes


def stash_list_error(directory: Path) -> str | None:
    """Why `read_stashes` may lack older stashes, or None if it has all of them.

    git takes a reflog that it can't read for an empty one, and goes on after a damaged
    entry, or one whose commit is missing. Raises GitError.
    """
    try:
        content = (directory / "logs" / _STASH).read_bytes()
    except FileNotFoundError:
        return None  # `read_stashes` has the one stash that there can be.
    except OSError as exc:
        reason = f"can't be read: {exc.strerror}"
    else:
        lines = sum(map(bool, content.split(b"\n")))
        usable = len(_log(directory, "--walk-reflogs", "%H", "%gd")) if lines else 0
        if usable >= lines:
            return None
        reason = f"is damaged: git can't use {lines - usable:,} of its {lines:,} lines"
    if not run_git(directory, "for-each-ref", _STASH):
        return None  # There is no stash at all.
    return f"git's list of them, logs/{_STASH}, {reason}"


def _log(directory: Path, option: str, *fields: str) -> list[list[str]]:
    """Fields of each commit of the stash. `rev-list` doesn't fill those of a reflog."""
    output = run_git(
        directory,
        "log",
        option,
        "--no-patch",
        "--no-show-signature",
        "--no-color",
        "--date=raw",
        f"--format={'%x00'.join(fields)}",
        _STASH,
        "--",
    )
    return [line.split("\0") for line in output.split("\n") if "\0" in line]


def create_bundle(repository: Path, record: GitRecord, bundle: Path) -> bool:
    """Bundle all refs of a record into a new file. False if there is nothing to save.

    With `only_unpushed`, commits on a remote are left out, and so are refs that lead
    only to those. `repository` is one from `create_borrowing_repository`. Raises
    GitError.
    """
    refs = record.refs | record.extra_refs
    if not refs:
        return False
    write_refs(repository, record)
    but = []
    if record.only_unpushed:
        but = not_on(tracked_remotes(record.refs, record.remotes))
    try:
        # Replacement objects are saved as refs, and mustn't stand in for the real ones.
        run_git(
            repository, "--no-replace-objects", "bundle", "create", "--quiet",
            str(bundle), "--all", *but, in_english=True,
        )  # fmt: skip
    except GitError as exc:
        if record.only_unpushed and _EMPTY_BUNDLE in exc.output:
            return False
        raise
    bundled = {}
    heads = run_git(repository, "bundle", "list-heads", str(bundle))
    for line in filter(None, heads.split("\n")):
        object_id, _, name = line.partition(" ")
        if name != "HEAD":
            bundled[name] = object_id
    expected = refs
    if record.only_unpushed:
        expected = {name: of for name, of in refs.items() if name in bundled}
    if bundled != expected:
        raise GitError("the bundle that git made doesn't have all refs")
    return True


def check_bundle(
    bundle: Path, record: GitRecord, scratch: Path, repository: Path
) -> None:
    """Raise GitError unless a new bundle can be used.

    git copies damaged objects from a pack into a bundle without noticing. `scratch` is
    the path of a repository that exists only during the check, and `repository` is the
    one that the bundle was made from.
    """
    create_bare_repository(scratch, record.object_format)
    refs = record.refs | record.extra_refs
    if record.only_unpushed:
        # The bundle builds on commits that it doesn't have.
        borrow_objects(scratch, [repository / OBJECTS])
        refs = read_bundle_header(bundle).refs
    run_git(scratch, "bundle", "unbundle", str(bundle), isolated=True)
    tips = [f"{object_id}\n" for object_id in refs.values()]
    if record.only_unpushed:
        tips += [
            f"^{record.refs[name]}\n"
            for remote in tracked_remotes(record.refs, record.remotes)
            for name in record.refs
            if name.startswith(f"{REMOTES}{remote}/")
        ]
    run_git(
        scratch, "rev-list", "--objects", "--quiet", "--stdin",
        stdin="".join(tips).encode(), isolated=True,
    )  # fmt: skip
    shutil.rmtree(scratch)


def packed_refs(record: GitRecord) -> bytes:
    """All refs of a record as git's own file `packed-refs`.

    In this one file, names that differ only in case can't clash on any file system.
    """
    refs = record.refs | record.extra_refs
    lines = [f"{object_id} {name}\n" for name, object_id in sorted(refs.items())]
    return os.fsencode("".join(lines))


def write_refs(repository: Path, record: GitRecord) -> None:
    """Give a repository of private-sync the refs and the HEAD of a record."""
    (repository / PACKED_REFS).write_bytes(packed_refs(record))
    head = record.head
    content = f"ref: {head.branch}\n" if head.branch else f"{head.commit}\n"
    (repository / "HEAD").write_bytes(os.fsencode(content))


def save_object_files(
    project: Project, record: GitRecord, repository: Path, written: Path, into: Path
) -> None:
    """Copy the files that hold the objects of an incomplete clone, and list its refs.

    `repository` and `written` are from `create_borrowing_repository`, and `into` is an
    existing directory. What was copied is then checked, because the source may have
    changed meanwhile. Raises GitError if anything is damaged or missing.
    """
    source = project.git_directory
    assert source is not None
    if record.is_shallow:
        # First, so that a fetch meanwhile leaves more objects than this asks for.
        shutil.copyfile(source / SHALLOW, into / SHALLOW)
        shutil.copyfile(into / SHALLOW, repository / SHALLOW)
    directories = [*object_directories(source), written / OBJECTS]
    copy_object_files(directories, into / OBJECTS)
    (into / PACKED_REFS).write_bytes(packed_refs(record))
    borrow_objects(repository, [into / OBJECTS])
    write_refs(repository, record)
    check_objects(repository, record)


def check_objects(directory: Path, record: GitRecord) -> str | None:
    """Run `git fsck` on a repository made from a record or an Archive.

    Returns what git says about objects that are whole but break a rule of its format.
    Raises GitError if something is damaged or missing.
    """
    try:
        run_git(
            directory, "fsck", "--full", "--no-dangling", "--no-progress",
            isolated=True, settings=MAY_LACK_OBJECTS if record.is_partial else {},
        )  # fmt: skip
    except GitError as exc:
        is_whole = exc.exit_code is not None and not exc.exit_code & ~_BAD_OBJECTS
        if is_whole and all(map(_ODD_OBJECT.match, exc.output.splitlines())):
            return exc.output
        raise
    return None


def create_borrowing_repository(
    project: Project, record: GitRecord, repository: Path, written: Path
) -> None:
    """Create a bare repository without refs that uses the objects of a Project.

    `written` becomes a repository for new objects, which `repository` uses too. It
    borrows nothing, because git sets the time of an object that it finds when it is
    about to write the same one. Raises GitError.
    """
    source = project.git_directory
    assert source is not None
    for directory in (repository, written):
        create_bare_repository(directory, record.object_format)
    borrow_objects(repository, [*object_directories(source), written / OBJECTS])
