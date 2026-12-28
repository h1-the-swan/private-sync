"""Save the unpushed commits of a nested repository so that a restore needs no remote.

A bundle of those commits builds on others, and git makes no repository of it without
them. So the Archive has git's own files for a clone that is both shallow and partial.
Its history starts at the commits that the unpushed ones build on. Of those, and of
commits that are checked out, it has the list of files. git takes the content of files
that didn't change since to be on the remote, and accepts that it is missing.

What is on a remote is known from the remote-tracking refs, as of the last fetch or
push.
"""

from __future__ import annotations

import shutil
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from private_sync.git_history import (
    GitRecord,
    check_objects,
    packed_refs,
    write_refs,
)
from private_sync.git_status import GitError, run_git
from private_sync.object_files import (
    MAY_LACK_OBJECTS,
    OBJECTS,
    PACKED_REFS,
    SHALLOW,
    borrow_objects,
)
from private_sync.object_lookup import GitObject, look_up
from private_sync.project import Project
from private_sync.unpushed_history import (
    REMOTES,
    find_pushed,
    not_on,
    tracked_remotes,
    without_trees,
)

_READ_BY_GIT = (".gitattributes", ".gitmodules")


@dataclass
class _Commits:
    """`bases` are the commits on a remote where the saved history starts, and `listed`
    those of them whose lists of files are needed. `unpushed` are on no remote."""

    unpushed: set[str]
    bases: set[str]
    listed: set[str]


def save_unpushed_objects(
    project: Project, record: GitRecord, repository: Path, into: Path
) -> GitRecord | None:
    """Write the files into `into`, an existing directory, and return the record of a
    repository with just that.

    Returns None if nothing builds on a commit of the remote, so that a bundle has the
    same. `repository` is from `create_borrowing_repository`. Raises GitError if
    anything is damaged or missing, also in what was written.
    """
    source = project.git_directory
    assert source is not None
    remotes = tracked_remotes(record.refs, record.remotes)
    prefixes = tuple(f"{REMOTES}{name}/" for name in remotes)
    if record.is_shallow:
        shutil.copyfile(source / SHALLOW, repository / SHALLOW)
    write_refs(repository, record)
    kept = {
        name: of for name, of in record.refs.items() if not name.startswith(prefixes)
    }
    tips = {*kept.values(), *record.extra_refs.values()}
    commits = _sort_commits(repository, record, tips, not_on(remotes))
    if not commits.bases:
        return None

    (into / OBJECTS / "pack").mkdir(parents=True)
    may_lack = ["--missing=allow-promisor"] if record.is_partial else []
    without = without_trees(repository, commits.listed, is_partial=record.is_partial)
    objects = _git(
        repository, "rev-list", "--objects", "--no-object-names", *may_lack, "--stdin",
        *not_on(remotes), lines=[*sorted(tips), *without],
    )  # fmt: skip
    _pack(repository, objects.split(), into, may_lack)
    lists = []
    if commits.listed:
        lists = _git(
            repository, "rev-list", "--objects", "--no-object-names", "--no-walk",
            "--filter=blob:none", *may_lack, "--stdin", lines=sorted(commits.listed),
        ).split()  # fmt: skip
    # git lets objects in such a pack name others that aren't there.
    needed = _settings_for_git(repository, {*record.heads, *record.extra_refs.values()})
    pack = _pack(repository, {*commits.bases, *lists, *needed}, into, may_lack)
    assert pack is not None
    pack.with_suffix(".promisor").touch()

    ends = set(commits.bases)
    if record.is_shallow:
        ends |= commits.unpushed & set((repository / SHALLOW).read_text().split())
    (into / SHALLOW).write_text("".join(f"{commit}\n" for commit in sorted(ends)))
    refs = kept | {
        name: of
        for name, of in record.refs.items()
        if name.startswith(prefixes) and of in commits.bases
    }
    result = replace(
        record,
        refs=refs,
        symbolic_refs={
            name: target
            for name, target in record.symbolic_refs.items()
            if target in refs or not name.startswith(prefixes)
        },
        is_shallow=True,
        is_partial=True,
        leaves_out_pushed=True,
        promisors=remotes,
    )
    (into / PACKED_REFS).write_bytes(packed_refs(result))
    shutil.copyfile(into / SHALLOW, repository / SHALLOW)
    borrow_objects(repository, [into / OBJECTS])
    write_refs(repository, result)
    check_objects(repository, result)
    return result


def commits_of_remotes(objects: Path, starts: Collection[str]) -> set[str]:
    """Which of the commits that a saved history starts at were on a remote.

    `objects` is what `save_unpushed_objects` wrote, from an Archive.
    """
    found: set[str] = set()
    for file in (objects / "pack").glob("*.promisor"):
        index = file.with_suffix(".idx").read_bytes()
        lines = run_git(objects, "show-index", stdin=index, isolated=True)
        found.update(line.split(" ")[1] for line in lines.splitlines())
    return found.intersection(starts)


def _sort_commits(
    repository: Path, record: GitRecord, tips: Collection[str], but: list[str]
) -> _Commits:
    """Find the commits that `tips` lead to, which can also be tags or trees."""
    unpushed, boundary = find_pushed(repository, sorted(tips), but)
    found = _look_up(repository, (f"{name}^{{commit}}" for name in sorted(tips)))
    named = {item.name for item in found if item and item.kind == "commit"}
    return _Commits(
        unpushed,
        boundary | ((named | record.heads) - unpushed),
        boundary | (record.heads - unpushed),
    )


def _settings_for_git(repository: Path, checked_out: Collection[str]) -> set[str]:
    """The files that git reads from its objects when a checkout lacks them. Without
    their content, `git status` and other commands would fail until the remote is there.
    """
    found = set()
    for name in sorted(checked_out):
        try:
            entries = _git(repository, "ls-tree", "-r", "-z", name, lines=())
        except GitError:
            continue  # It is a blob, or a partial clone lacks some of its trees.
        for entry in filter(None, entries.split("\0")):
            described, _, path = entry.partition("\t")
            if path.rpartition("/")[2] in _READ_BY_GIT:
                found.add(described.split(" ")[2])
    items = _look_up(repository, sorted(found))
    return {item.name for item in items if item and item.kind == "blob"}


def _pack(
    repository: Path, objects: Collection[str], into: Path, may_lack: Iterable[str]
) -> Path | None:
    """Write these objects to a new pack, and return its path unless there are none.

    With the option in `may_lack`, git accepts that the tree of a commit is missing. It
    still fails if one of `objects` is.
    """
    if not objects:
        return None
    place = into / OBJECTS / "pack"
    name = _git(
        repository, "pack-objects", "--quiet", *may_lack, str(place / "pack"),
        lines=sorted(objects),
    )  # fmt: skip
    pack = place / f"pack-{name.strip()}.pack"
    # A cache that only newer versions of git know.
    pack.with_suffix(".rev").unlink(missing_ok=True)
    return pack


def _look_up(repository: Path, names: Iterable[str]) -> list[GitObject | None]:
    return look_up(
        repository, names, follow_replacements=False, settings=MAY_LACK_OBJECTS
    )


def _git(repository: Path, *args: str, lines: Iterable[str]) -> str:
    return run_git(
        repository, "--no-replace-objects", *args,
        stdin="".join(f"{line}\n" for line in lines).encode(),
        settings=MAY_LACK_OBJECTS,
    )  # fmt: skip
