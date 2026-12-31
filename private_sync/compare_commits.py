"""Find the commits and staged content of an Archive that a Project doesn't have."""

from __future__ import annotations

import os
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.blob_contents import blob_checksums
from private_sync.checked_archive import CheckedArchive
from private_sync.compare_files import content_here, saved_content
from private_sync.damaged_repository import rebuild_damaged
from private_sync.git_history import (
    BROKEN_REF,
    INDEX,
    GitRecord,
    Head,
    Stash,
    read_refs,
    stash_list_error,
)
from private_sync.git_status import GITLINK, GitError, index_entries, run_git
from private_sync.object_files import (
    OBJECTS,
    SHALLOW,
    borrow_objects,
    object_directories,
)
from private_sync.object_lookup import look_up
from private_sync.project import Project
from private_sync.rebuild import BaseMissing, rebuild_repository
from private_sync.saved_state import (
    GIT_COPY,
    GIT_DIRECTORY,
    INDEX_CHANGES,
    INTENT_TO_ADD,
    git_files_directory,
)
from private_sync.state_restorer import TreeMissing, load_index, staged_entries
from private_sync.unpushed_history import REMOTES
from private_sync.unpushed_objects import commits_of_remotes

# How many refs are described, and how many of those with the subjects of commits.
MAX_REFS = 200
MAX_REFS_WITH_SUBJECTS = 20
_MAX_SUBJECTS = 3

_BRANCHES = "refs/heads/"
_TAGS = "refs/tags/"


@dataclass(frozen=True, slots=True)
class Commit:
    """`time` is in seconds, and is what the commit claims."""

    time: int
    subject: str


@dataclass(frozen=True, slots=True)
class MissingRef:
    """A branch or something else that leads to commits that aren't here.

    `name` is for people. `commits` counts those commits, and `unpushed` those of them
    that were on no remote as far as the Archive shows. `newest` are a few of them.
    """

    name: str
    commits: int
    unpushed: int
    newest: list[Commit] = field(default_factory=list)


@dataclass
class HistoryComparison:
    """What the history in an Archive has that a Project doesn't.

    `commits` counts the missing commits of all refs but remote-tracking branches, and
    `only_remote` those that only remote-tracking branches led to. `refs` starts with
    the newest, and `more_refs` counts those left out of it. `stashes` has their numbers
    in the stash list. `staged` are paths in the Archive of files with staged content
    that is nowhere else.

    `not_saved` maps names to commits that aren't here, for an Archive without the
    history. `is_unrelated` means that no commit in the Archive is here. `is_shallow`
    means that the Project lacks older commits itself.

    The others are for an Archive with only the commits that were on no remote.
    `base_missing` are commits that it builds on and that aren't here, so that nothing
    else is known. `on_remote` maps refs to commits that it doesn't have and that aren't
    here either.

    `stash_error` is why some of what is listed may be here, in an older stash.
    `damage` is why the commits of a repository can't be compared that was damaged when
    it was saved.
    """

    commits: int = 0
    only_remote: int = 0
    refs: list[MissingRef] = field(default_factory=list)
    more_refs: int = 0
    stashes: dict[int, Stash] = field(default_factory=dict)
    staged: list[str] = field(default_factory=list)
    not_saved: dict[str, str] = field(default_factory=dict)
    is_unrelated: bool = False
    is_shallow: bool = False
    base_missing: list[str] = field(default_factory=list)
    on_remote: dict[str, str] = field(default_factory=dict)
    stash_error: str | None = None
    damage: str | None = None

    @property
    def lists_anything(self) -> bool:
        return bool(
            self.commits
            or self.only_remote
            or self.refs
            or self.stashes
            or self.staged
            or self.not_saved
        )


def compare_history(
    archive: CheckedArchive, project: Project, directory: Path
) -> HistoryComparison:
    """Rebuild the history of the Archive in `directory`, and look for it here.

    A commit is missing if no ref, stash or HEAD of any Checkout here leads to it.
    `directory` must not exist, but the one above it must. It borrows the objects of the
    Project, so git finds what is missing without copying any. Raises GitError.
    """
    result = _compare(archive, project, directory)
    if project.git_directory is not None and result.lists_anything:
        result.stash_error = stash_list_error(project.git_directory)
    return result


def _compare(
    archive: CheckedArchive, project: Project, directory: Path
) -> HistoryComparison:
    if archive.manifest.git_copy is not None:
        return _compare_damaged(archive, project, directory)
    record = archive.manifest.git
    if record is None:
        return HistoryComparison()
    if not archive.manifest.includes_history:
        return _compare_names(record, project)
    try:
        bases = [project.git_directory] if project.git_directory else []
        pushed = _starts_on_remotes(archive, record)
        rebuilt = rebuild_repository(archive, directory, bases, temporary=True)
    except BaseMissing as exc:
        return HistoryComparison(base_missing=exc.commits)
    comparer = _HistoryComparer(archive, rebuilt.record, project, directory, pushed)
    result = comparer.run()
    result.on_remote = rebuilt.lacking
    return result


def _starts_on_remotes(archive: CheckedArchive, record: GitRecord) -> set[str]:
    """The commits of a remote that those of a nested repository build on."""
    if not record.leaves_out_pushed:
        return set()
    files = archive.root / GIT_DIRECTORY
    starts = (files / SHALLOW).read_text().split()
    return commits_of_remotes(files / OBJECTS, starts)


def _compare_damaged(
    archive: CheckedArchive, project: Project, directory: Path
) -> HistoryComparison:
    """Compare what git can use of a repository that it couldn't use as it was."""
    worktrees = [item.worktree for item in archive.manifest.checkouts if item.worktree]
    copy = archive.root / GIT_COPY
    files = archive.root / "from-copy"
    damaged = rebuild_damaged(copy, files, directory, worktrees)
    if damaged.directory is None:
        return HistoryComparison(damage="the Archive has none of its commits")
    try:
        return _HistoryComparer(archive, damaged.record, project, directory).run()
    except GitError as exc:
        # The Project may not have the commits that are missing either.
        return HistoryComparison(damage=str(exc))


def _compare_names(record: GitRecord, project: Project) -> HistoryComparison:
    """Look for the commits that an Archive without the history only names."""
    here: set[str] = set()
    source = project.git_directory
    if source is not None:
        here = set(read_refs(source)[0].values())  # Has the ids of tags too.
        reachable = run_git(
            source, "--no-replace-objects", "rev-list", "--stdin",
            stdin=_lines(_tips(source)),
        )  # fmt: skip
        here.update(reachable.splitlines())
    named = _refs(record) | _heads(record)
    return HistoryComparison(
        not_saved={name: of for name, of in named.items() if of not in here},
        is_unrelated=here.isdisjoint({*named.values(), *record.refs.values()}),
        is_shallow=_is_shallow(project),
    )


class _HistoryComparer:
    def __init__(
        self,
        archive: CheckedArchive,
        record: GitRecord,
        project: Project,
        directory: Path,
        pushed: Collection[str] = (),
    ) -> None:
        self._archive = archive
        self._record = record
        self._project = project
        self._repository = directory
        # Commits that were on a remote, besides those of remote-tracking branches.
        self._pushed = pushed
        self._here = b""  # What leads to the commits here, as input for `rev-list`.

    def run(self) -> HistoryComparison:
        # This writes to the new repository, so it comes before borrowing objects. For
        # an Archive with only unpushed commits, it writes nothing but an index.
        staged = self._staged_content()
        tips_here = self._borrow()
        self._here = "".join(f"^{commit}\n" for commit in tips_here).encode()

        record = self._record
        refs = self._commits_of(_refs(record) | _heads(record))
        remotes = self._commits_of(
            {name: of for name, of in record.refs.items() if name.startswith(REMOTES)}
        )
        on_remotes = {*remotes.values(), *self._pushed}
        if record.leaves_out_pushed and not self._project.is_repository:
            # There is no clone here at all, so these say nothing.
            self._here += "".join(f"^{commit}\n" for commit in on_remotes).encode()
        stashes = {number: stash.commit for number, stash in enumerate(record.stashes)}
        state = self._commits_of(_state_refs(record))
        named = {*refs.values(), *remotes.values(), *stashes.values()}
        # The newest first, as `rev-list` prints them.
        missing = dict(self._missing({*named, *state.values()}))
        pushed = set(dict(self._missing(on_remotes)))

        found = {name: tip for name, tip in refs.items() if tip in missing}
        ordered = sorted(found, key=lambda name: (-missing[found[name]], name))
        result = HistoryComparison(
            commits=len(self._missing({*refs.values(), *state.values()})),
            more_refs=max(0, len(ordered) - MAX_REFS),
            stashes={
                number: record.stashes[number]
                for number, commit in stashes.items()
                if commit in missing
            },
            is_shallow=_is_shallow(self._project),
        )
        for number, name in enumerate(ordered[:MAX_REFS]):
            commits = [commit for commit, _ in self._missing([found[name]])]
            count = _MAX_SUBJECTS if number < MAX_REFS_WITH_SUBJECTS else 0
            result.refs.append(self._describe(name, commits, pushed, count))
        for name, tip in state.items():
            # Mostly the commits from before a rebase or reset.
            if tip in missing and tip not in named:
                commits = [commit for commit, _ in self._missing([tip], but=named)]
                if commits:
                    result.refs.append(
                        self._describe(name, commits, pushed, _MAX_SUBJECTS)
                    )
        others = {*refs.values(), *stashes.values(), *state.values()}
        result.only_remote = len(self._missing(remotes.values(), but=others))
        if tips_here and missing:
            tips = {*named, *state.values()}
            everything = self._git("rev-list", "--count", "--stdin", stdin=_lines(tips))
            result.is_unrelated = int(everything) == len(missing)
        result.staged = self._staged_nowhere_else(staged, named)
        return result

    def _borrow(self) -> list[str]:
        """Use the objects of the Project, and return what leads to its commits."""
        source = self._project.git_directory
        if source is None:
            return []
        object_format = run_git(source, "rev-parse", "--show-object-format").strip()
        if object_format != self._record.object_format:
            return []  # No commit can be the same.
        borrow_objects(self._repository, object_directories(source))
        return _tips(source)

    def _git(self, *args: str, stdin: bytes = b"") -> str:
        return run_git(
            self._repository, "--no-replace-objects", *args, stdin=stdin, isolated=True
        )

    def _commits_of(self, named: dict[str, str]) -> dict[str, str]:
        """The commits that objects lead to. A tag can also be for something else."""
        found = look_up(
            self._repository,
            (f"{of}^{{commit}}" for of in named.values()),
            isolated=True,
            follow_replacements=False,
        )
        return {
            name: item.name
            for name, item in zip(named, found, strict=True)
            if item is not None and item.kind == "commit"
        }

    def _missing(
        self, tips: Collection[str], but: Iterable[str] = ()
    ) -> list[tuple[str, int]]:
        """The commits that aren't here, with their times. Leaves out those that `but`
        leads to."""
        if not tips:
            return []
        rest = "".join(f"^{commit}\n" for commit in but).encode()
        output = self._git(
            "rev-list",
            "--timestamp",
            "--stdin",
            stdin=_lines(tips) + rest + self._here,
        )
        pairs = (line.split(" ") for line in output.splitlines())
        return [(commit, int(time)) for time, commit in pairs]

    def _describe(
        self, name: str, commits: list[str], pushed: Collection[str], subjects: int
    ) -> MissingRef:
        newest = []
        if subjects:
            output = self._git(
                "log",
                "--no-walk=unsorted",
                "--stdin",
                "--no-show-signature",
                "--no-color",
                "--format=%ct %s",
                stdin=_lines(commits[:subjects]),
            )
            for line in output.removesuffix("\n").split("\n"):
                time, _, subject = line.partition(" ")
                newest.append(Commit(int(time), subject))
        unpushed = sum(commit not in pushed for commit in commits)
        return MissingRef(name, len(commits), unpushed, newest)

    # Staged content.

    def _staged_content(self) -> dict[str, tuple[str | None, str, str]]:
        """The Checkout, path and object id of staged files, by path in the Archive."""
        found = {}
        for checkout in self._archive.manifest.checkouts:
            files = self._archive.root / git_files_directory(checkout.worktree)
            changes = files / INDEX_CHANGES
            if checkout.head is None or not changes.exists():
                continue
            # Checks it.
            is_partial = self._record.is_partial
            try:
                load_index(
                    self._repository, checkout.head, files, is_partial=is_partial
                )
            except TreeMissing:
                continue
            intended = files / INTENT_TO_ADD
            names = intended.read_bytes() if intended.exists() else b""
            left_out = set(os.fsdecode(names).split("\0"))
            for mode, blob, stage, path in staged_entries(changes.read_bytes()):
                if mode == GITLINK or path in left_out:
                    continue
                name = f"{checkout.directory}/{path}"
                if stage:
                    name += f" (side {stage} of a conflict)"
                found[name] = (checkout.worktree, path, blob)
        return found

    def _staged_nowhere_else(
        self, staged: dict[str, tuple[str | None, str, str]], tips: Collection[str]
    ) -> list[str]:
        """Leave out what is in a file or a commit, on either side, or staged here."""
        if not staged:
            return []
        places = {item.worktree: item.path for item in self._project.checkouts}
        manifest = self._archive.manifest
        saved_files = {
            f"{checkout.directory}/{path}": file
            for checkout in manifest.checkouts
            for path, file in manifest.files_of(checkout).items()
        }
        files = {}
        for name, (worktree, path, _) in staged.items():
            saved = saved_files.get(name)
            files[name] = {saved_content(saved)} if saved is not None else set()
            if worktree in places:
                here = content_here(places[worktree], path)
                files[name] |= {here} if here is not None else set()
        wanted: dict[str, set[int]] = {}
        for name, (_, _, blob) in staged.items():
            wanted.setdefault(blob, set()).update(size for size, _ in files[name])
        contents = blob_checksums(self._repository, wanted, isolated=True)
        left = {
            name: blob
            for name, (_, _, blob) in staged.items()
            if contents.get(blob) not in files[name]
        }
        if left:
            known = self._objects_here()
            objects = ("rev-list", "--objects", "--no-object-names")
            # A partial clone lacks some, which can't be the staged content here.
            objects += ("--missing=allow-any",)
            if tips:
                known.update(
                    self._git(*objects, "--stdin", stdin=_lines(tips)).splitlines()
                )
            left = {name: blob for name, blob in left.items() if blob not in known}
        return sorted(left)

    def _objects_here(self) -> set[str]:
        """The objects of all commits here, and of the index of each Checkout."""
        source = self._project.git_directory
        if source is None:
            return set()
        known = set(
            run_git(
                source,
                "--no-replace-objects",
                "rev-list",
                "--objects",
                "--no-object-names",
                "--missing=allow-any",
                "--stdin",
                stdin=_lines(_tips(source)),
            ).splitlines()
        )
        for checkout in self._project.checkouts:
            try:
                known.update(entry.object_id for entry in index_entries(checkout.path))
            except GitError:
                continue  # More is listed then.
        return known


def _refs(record: GitRecord) -> dict[str, str]:
    """Names for people of all refs but remote-tracking ones, with their objects."""
    found = {}
    for name, object_id in record.refs.items():
        if name.startswith(_BRANCHES):
            found[name.removeprefix(_BRANCHES)] = object_id
        elif name.startswith(_TAGS):
            found[f"tag {name.removeprefix(_TAGS)}"] = object_id
        elif not name.startswith(REMOTES):
            found[name] = object_id
    return found


def _heads(record: GitRecord) -> dict[str, str]:
    """The commit of each detached HEAD."""
    heads: dict[str | None, Head] = {None: record.head, **record.worktree_heads}
    return {
        f"HEAD of {_checkout_name(worktree)}": head.commit
        for worktree, head in heads.items()
        if head.commit is not None and head.branch is None
    }


def _state_refs(record: GitRecord) -> dict[str, str]:
    """What only the files of an operation such as a rebase named, or `git bisect`."""
    found = {}
    for worktree, refs in record.checkout_refs.items():
        for number, ref in enumerate(refs, start=1):
            if ref.stands_for != INDEX:
                name = ref.stands_for or f"a rebase, reset or merge ({number})"
                found[f"{name} in {_checkout_name(worktree)}"] = ref.object_id
    return found


def _checkout_name(worktree: str | None) -> str:
    return "the main checkout" if worktree is None else f"worktree {worktree}"


def _tips(source: Path) -> list[str]:
    """The commits of all refs, stashes and HEADs in a git directory."""
    options = ("--no-replace-objects", "rev-list")
    tips = run_git(
        source, *options, "--no-walk", "--all", fatal_warning=BROKEN_REF
    ).split()
    # This stands for the HEAD of every Checkout too. Only a reflog has older stashes.
    stashes = run_git(source, *options, "-g", "--ignore-missing", "refs/stash")
    return [*tips, *stashes.split()]


def _is_shallow(project: Project) -> bool:
    source = project.git_directory
    return source is not None and (source / "shallow").exists()


def _lines(commits: Iterable[str]) -> bytes:
    return "".join(f"{commit}\n" for commit in commits).encode()
