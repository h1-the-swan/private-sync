"""Find the repositories inside a Checkout, and scan each of them like any other.

A submodule or a clone in a directory of a Project has Checkouts and a history of its
own. Its files get their Layers from its own git state, and from the Project's Rules by
their paths in the outer Checkout, where an Archive has them too. `plan.py` puts the
Checkouts that share a git directory together and plans their history.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from private_sync.checkout import (
    GIT_FAILED,
    UNREADABLE,
    CheckoutScan,
    IgnoredPath,
    NestedPlace,
    Notice,
    scan_checkout,
)
from private_sync.discovery import is_git_directory
from private_sync.git_history import GitRecord, try_git_record
from private_sync.git_status import GitError, has_sparse_index
from private_sync.layers import GitState
from private_sync.project import Checkout, Project, ProjectError, resolve_project
from private_sync.rules import Rules
from private_sync.saved_state import git_directories
from private_sync.user_directories import check_cache_place


@dataclass
class NestedCheckout:
    """A repository found at `path` in a Checkout of the outer one.

    `record` is None if git can't use it, and `scan` is for a bare repository.
    `is_known` means that git has this place on record as a Checkout of the repository.
    """

    path: str
    project: Project
    record: GitRecord | None
    scan: CheckoutScan | None = None
    is_known: bool = False


@dataclass
class FullScan:
    """A Checkout with everything in it. `scan` has the files of nested repositories as
    well, with their paths in the outer Checkout, and `nested` has each by itself."""

    scan: CheckoutScan
    nested: list[NestedCheckout] = field(default_factory=list)


def scan_with_nested(
    root: Path,
    rules: Rules,
    *,
    directory: str,
    worktree: str | None = None,
    leave_out: Collection[Path] = (),
    within: str = "",
    without_git: GitState | None = None,
    git_errors: Mapping[Path, GitError] = {},
) -> FullScan:
    """Scan a Checkout and all repositories in it. The options are those of
    `scan_checkout`, and `directory` is the one in an Archive. `git_errors` are for
    nested repositories that git can't use, by their git directory."""
    scan = scan_checkout(
        root,
        rules,
        worktree=worktree,
        leave_out=leave_out,
        within=within,
        without_git=without_git,
    )
    scan.directory = directory
    result = FullScan(scan)
    places = list(scan.nested)
    if not places:
        return result
    while places:
        place = places.pop()
        inside = _within(within, place.path)
        nested, own = _look_at(scan, place, rules, leave_out, inside, git_errors)
        if nested is not None:
            result.nested.append(nested)
        places += _merge(scan, own)
    result.nested.sort(key=lambda item: item.path)
    for items in (scan.files, scan.ignored, scan.problems, scan.notes, scan.nested):
        items.sort(key=lambda item: item.path)
    scan.left_out.sort()
    scan.empty_submodules.sort()
    return result


def _within(within: str, place: str) -> str:
    """The part of a path that is inside a nested repository, or "" for all of it."""
    return within.removeprefix(f"{place}/") if within.startswith(f"{place}/") else ""


def _look_at(
    outer: CheckoutScan,
    place: NestedPlace,
    rules: Rules,
    leave_out: Collection[Path],
    within: str,
    git_errors: Mapping[Path, GitError],
) -> tuple[NestedCheckout | None, CheckoutScan]:
    """Resolve and scan one nested repository, with paths relative to its own root."""
    root = outer.root / place.path
    directory = f"{outer.directory}/{place.path}"
    nothing = CheckoutScan(root, None, False, directory=directory)
    try:
        project = resolve_project(root)
    except ProjectError as exc:
        nothing.problems.append(Notice(UNREADABLE, "", str(exc)))
        return None, nothing
    if project.git_error is None and project.git_directory is not None:
        project.git_error = git_errors.get(project.git_directory)
    refuse_cache_in(project, [outer.root, *leave_out])
    nested = NestedCheckout(place.path, project, try_git_record(project))
    if place.is_bare:
        inside = [item.path for item in project.worktrees if root in item.path.parents]
        nothing.nested = [
            NestedPlace(str(it.relative_to(root)), place.rule) for it in inside
        ]
        return nested, nothing

    known = [item for item in project.checkouts if item.path == root]
    nested.is_known = bool(known)
    without_git = GitState.NO_GIT if project.git_error is not None else None
    problems = []
    if not known and project.is_bare:
        without_git = GitState.NESTED  # The files beside a bare repository.
    elif not known:
        without_git = GitState.NO_GIT
        message = (
            "all files are split by size, because git has another place on record for "
            "this checkout, which may be a copy or have been moved"
        )
        problems.append(Notice(GIT_FAILED, "", message))
    checkout = known[0] if known else Checkout(root)
    others = [*leave_out, *([project.git_directory] if project.git_directory else [])]
    scan = scan_checkout(
        root,
        rules,
        worktree=checkout.worktree,
        leave_out=others,
        within=within,
        without_git=without_git,
        inside=place.path,
        rule=place.rule,
        in_linked_worktree=outer.worktree is not None,
    )
    scan.directory = directory
    scan.problems += problems
    if known or not project.is_bare:
        nested.scan = scan
    return nested, scan


def refuse_cache_in(nested: Project, places: Collection[Path]) -> None:
    """Count a nested repository as one that git can't use if git needs a copy of its
    index, which would be in one of these places. They belong to the outer Project."""
    if nested.git_directory is None or nested.git_error is not None:
        return
    try:
        check_cache_place(places)
    except OSError as exc:
        try:
            if any(
                map(has_sparse_index, git_directories(nested.git_directory).values())
            ):
                nested.git_error = GitError(str(exc))
        except GitError:
            pass  # The index is damaged, which the scan reports.


def _merge(outer: CheckoutScan, own: CheckoutScan) -> list[NestedPlace]:
    """Add what a scan found to that of the outer Checkout. Returns the repositories
    in it, by their paths there."""
    inside = str(own.root.relative_to(outer.root))

    def there(path: str) -> str:
        return f"{inside}/{path}" if path else inside

    outer.files += [replace(it, path=there(it.path)) for it in own.files]
    outer.ignored += [IgnoredPath(there(it.path), it.assignment) for it in own.ignored]
    outer.problems += [replace(it, path=there(it.path)) for it in own.problems]
    outer.notes += [replace(it, path=there(it.path)) for it in own.notes]
    outer.left_out += map(there, own.left_out)
    outer.empty_submodules += map(there, own.empty_submodules)
    places = [replace(it, path=there(it.path)) for it in own.nested]
    outer.nested += places
    return places


def submodule_git_directories(git_directory: Path) -> Iterator[Path]:
    """The git directories that a repository keeps for its submodules.

    Each linked worktree has its own. They stay when a submodule is removed.
    """
    parents = [git_directory]
    try:
        with os.scandir(git_directory / "worktrees") as entries:
            parents += sorted(Path(entry.path) for entry in entries)
    except OSError:
        pass
    for parent in parents:
        for dirpath, dirnames, _ in os.walk(parent / "modules"):
            dirnames.sort()
            if is_git_directory(Path(dirpath)):
                yield Path(dirpath)
                dirnames.clear()
