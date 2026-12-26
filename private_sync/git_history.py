"""Read the refs of a Project, and save their history as a git bundle."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.git_status import GitError, remote_urls, run_git
from private_sync.history import is_incomplete_clone
from private_sync.paths import quote_path
from private_sync.project import Project

# Where a bundle keeps commits that no ref of the source leads to.
_EXTRA_REFS = "refs/private-sync"
_STASH = "refs/stash"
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


@dataclass
class GitRecord:
    """What git knows about a Project as a whole.

    `refs` maps names to object ids, without symbolic refs and stashes. `symbolic_refs`
    maps names to other names. `worktree_heads` is by git's name for the worktree, and
    includes missing ones. `remotes` maps names to URLs without credentials.
    """

    object_format: str
    refs: dict[str, str]
    symbolic_refs: dict[str, str]
    head: Head
    worktree_heads: dict[str, Head] = field(default_factory=dict)
    remotes: dict[str, str] = field(default_factory=dict)

    @property
    def extra_refs(self) -> dict[str, str]:
        """Refs that are only in the bundle, with their object ids."""
        return {
            head.saved_as: head.commit
            for head in (self.head, *self.worktree_heads.values())
            if head.saved_as is not None and head.commit is not None
        }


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


def create_bundle(project: Project, record: GitRecord, directory: Path) -> Path | None:
    """Bundle all refs of a record, and return the file, or None if there are no refs.

    `directory` is for temporary files, and takes the bundle as well. Raises GitError.
    """
    assert project.git_directory is not None
    if is_incomplete_clone(project.git_directory):
        raise GitError(
            "this is a shallow or partial clone, which lacks some of the history. "
            "private-sync can't save the history of one yet. `git fetch --unshallow`, "
            "or a full clone, gives a copy that it can save. `--through unsaved` "
            "leaves the history out"
        )
    refs = record.refs | record.extra_refs
    if not refs:
        return None
    repository = directory / "history.git"
    _create_borrowing_repository(repository, project.git_directory, record, refs)
    bundle = directory / "history.bundle"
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
    return bundle


def _create_borrowing_repository(
    repository: Path, source: Path, record: GitRecord, refs: dict[str, str]
) -> None:
    """Create a bare repository with these refs that uses the objects of `source`."""
    repository.mkdir()
    run_git(
        repository,
        # A repository in another format wouldn't read `packed-refs`.
        "-c",
        "init.defaultRefFormat=files",
        "init",
        "--quiet",
        "--bare",
        "--template=",
        f"--object-format={record.object_format}",
    )
    # git ignores relative paths in the alternates of alternates, and stops after a few
    # levels, so list everything that the source uses. git prints and reads the paths
    # in the same quoted form.
    objects = run_git(source, "rev-parse", "--git-path", "objects").removesuffix("\n")
    lines = [quote_path(os.path.realpath(source / objects))]
    for line in run_git(source, "count-objects", "-v").split("\n"):
        if line.startswith("alternate: "):
            lines.append(line.removeprefix("alternate: "))
    info = repository / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_text("\n".join(lines) + "\n")

    # In this one file, names that differ only in case can't clash on any file system.
    packed = "".join(f"{object_id} {name}\n" for name, object_id in refs.items())
    (repository / "packed-refs").write_bytes(os.fsencode(packed))
    head = record.head
    content = f"ref: {head.branch}\n" if head.branch else f"{head.commit}\n"
    (repository / "HEAD").write_bytes(os.fsencode(content))
