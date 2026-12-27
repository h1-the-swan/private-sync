"""Read the refs of a Project, and save their history as a git bundle."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.git_status import GitError, remote_urls, run_git
from private_sync.history import is_incomplete_clone
from private_sync.paths import quote_path
from private_sync.project import Project

# Where a bundle keeps commits that no ref of the source leads to.
_EXTRA_REFS = "refs/private-sync"
_STASH = "refs/stash"
# What an ExtraRef stands for if it holds staged content.
INDEX = "index"
_BROKEN_REF = "ignoring broken ref"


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


@dataclass
class GitRecord:
    """What git knows about a Project as a whole.

    `refs` maps names to object ids, without symbolic refs and stashes. `symbolic_refs`
    maps names to other names. `worktree_heads` is by git's name for the worktree, and
    includes missing ones. `remotes` maps names to URLs without credentials.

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
        fatal_warning=_BROKEN_REF,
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
    return GitRecord(
        object_format=run_git(directory, "rev-parse", "--show-object-format").strip(),
        refs=refs,
        symbolic_refs=symbolic_refs,
        head=_read_head(directory, "HEAD", f"{extra}/head"),
        worktree_heads=_read_worktree_heads(project, directory, extra),
        remotes=remote_urls(directory),
        extra=extra,
    )


def _read_worktree_heads(
    project: Project, directory: Path, extra: str
) -> dict[str, Head]:
    names = {item.worktree for item in project.worktrees}
    missing = {item.worktree for item in project.missing}
    heads: dict[str, Head] = {}
    for number, name in enumerate(sorted(filter(None, names | missing)), start=1):
        # The name itself may hold characters that a ref can't.
        saved_as = f"{extra}/worktrees/{number}"
        try:
            heads[name] = _read_head(directory, f"worktrees/{name}/HEAD", saved_as)
        except GitError:
            if name in names:
                raise
    return heads


def _read_head(directory: Path, name: str, saved_as: str) -> Head:
    branch = _answer(directory, "symbolic-ref", "--quiet", name)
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
    """Bundle all refs of a record into a new file. False if there are no refs.

    `repository` is one from `create_borrowing_repository`. Raises GitError.
    """
    refs = record.refs | record.extra_refs
    if not refs:
        return False
    # In this one file, names that differ only in case can't clash on any file system.
    packed = "".join(f"{object_id} {name}\n" for name, object_id in refs.items())
    (repository / "packed-refs").write_bytes(os.fsencode(packed))
    head = record.head
    content = f"ref: {head.branch}\n" if head.branch else f"{head.commit}\n"
    (repository / "HEAD").write_bytes(os.fsencode(content))
    # Replacement objects are saved as refs, and mustn't stand in for the real ones.
    run_git(
        repository,
        "--no-replace-objects",
        "bundle",
        "create",
        "--quiet",
        str(bundle),
        "--all",
    )
    bundled = {}
    heads = run_git(repository, "bundle", "list-heads", str(bundle))
    for line in filter(None, heads.split("\n")):
        object_id, _, name = line.partition(" ")
        if name != "HEAD":
            bundled[name] = object_id
    if bundled != refs:
        raise GitError("the bundle that git made doesn't have all refs")
    return True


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
    if is_incomplete_clone(source):
        raise GitError(
            "this is a shallow or partial clone, which lacks some of the history. "
            "private-sync can't save the history of one yet. `git fetch --unshallow`, "
            "or a full clone, gives a copy that it can save. `--through unsaved` "
            "leaves the history out"
        )
    for directory in (repository, written):
        directory.mkdir()
        run_git(
            directory,
            # A repository in another format wouldn't read `packed-refs`.
            "-c",
            "init.defaultRefFormat=files",
            "init",
            "--quiet",
            "--bare",
            "--template=",
            f"--object-format={record.object_format}",
        )
    borrow_objects(repository, source, quote_path(str(written / "objects")))


def borrow_objects(repository: Path, source: Path, *others: str) -> None:
    """Let a repository use all objects of the git directory `source`.

    `others` are more directories of objects, quoted like git does. Nothing may be
    written to `repository` from then on, because git sets the time of an object that it
    finds in `source` when it is about to write the same one. Raises GitError.
    """
    # git ignores relative paths in the alternates of alternates, and stops after a few
    # levels, so list everything that the source uses. git prints and reads the paths
    # in the same quoted form.
    objects = run_git(source, "rev-parse", "--git-path", "objects").removesuffix("\n")
    lines = [quote_path(os.path.realpath(source / objects)), *others]
    for line in run_git(source, "count-objects", "-v").split("\n"):
        if line.startswith("alternate: "):
            lines.append(line.removeprefix("alternate: "))
    info = repository / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_text("\n".join(lines) + "\n")
