"""Decide what a backup of a Project contains."""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from private_sync.checkout import (
    GIT_FAILED,
    CheckoutScan,
    Notice,
)
from private_sync.config import ConfigError, load_project_settings
from private_sync.git_directory_copy import git_directory_size
from private_sync.git_history import GitRecord, stash_list_error, try_git_record
from private_sync.git_names import is_git_name
from private_sync.git_status import GitError
from private_sync.history import (
    HistoryForm,
    count_unpushed_commits,
    estimate_history_size,
    has_only_pushed_content,
    history_form,
)
from private_sync.layers import HISTORY, LAYERS, GitState, Layer
from private_sync.lfs_objects import (
    LFS_NOT_SAVED,
    LfsObject,
    LfsObjects,
    count_copies,
    find_lfs_objects,
)
from private_sync.nested import (
    NestedCheckout,
    refuse_cache_in,
    scan_with_nested,
    submodule_git_directories,
)
from private_sync.old_ignore_file import unused_file_message
from private_sync.paths import display_path
from private_sync.project import (
    OUTSIDE_CHECKOUTS,
    UNLISTED_CHECKOUT,
    MissingCheckout,
    Project,
    ProjectError,
    combine_projects,
    resolve_project,
)
from private_sync.quantities import count
from private_sync.rules import RULES_FILE_NAME, Rules, load_rules
from private_sync.saved_state import (
    GIT_STATE,
    STATE_DIRECTORIES,
    STATE_FILES,
    checkout_directory,
    git_directories,
)
from private_sync.surrounding_repository import find_surrounding_repository
from private_sync.user_directories import config_file

MISSING_WORKTREE = "missing-worktree"
MISSING_MAIN_CHECKOUT = "missing-main-checkout"
UNUSED_IGNORE_FILE = "unused-ignore-file"
CONFIG_UNUSABLE = "config-unusable"
ONLY_UNPUSHED = "only-unpushed-commits"
SETTING_UNUSED = "setting-without-effect"
OUTSIDE_PROJECT = "nested-checkout-outside"
NOTHING_TO_SAVE = "nothing-to-save"
INSIDE_REPOSITORY = "inside-repository"


@dataclass(frozen=True)
class LayerTotal:
    """The content of a Layer in bytes, and of it together with all Layers before it.

    `files` counts what is copied one by one, so it is 0 for `history`. A file of
    Git LFS can be part of `history` only up to the Layer that has it as a file, so that
    `size_through` can be less than the sum of the sizes.
    """

    layer: Layer
    files: int
    size: int
    size_through: int


@dataclass
class Plan:
    """The content of a Project by Layer, over all its Checkouts.

    `history_form` is how a backup saves the history, and `history_size` is an estimate
    in bytes, without `lfs`, which is what it needs from the store of Git LFS. All three
    are None for a plain directory, and `lfs` also without such a store.
    `only_unpushed` is the user's setting to save only commits on no remote.
    `git_error` is why git can't use the repository, and `index_error` is why it can't
    read staged content in one that it can use. `stash_error` is why older stashes may
    be missing in one. `unpushed_commits` is None if git couldn't count them. `problems`
    are about the Project as a whole, and each Checkout has its own as well.

    `record` is what git knew of the repository when it was planned.
    `nested` are the repositories inside the Checkouts. The files of those are among the
    ones of the Checkout around them, while their history comes on top.
    """

    project: Project
    rules: Rules
    checkouts: list[CheckoutScan]
    history_form: HistoryForm | None = None
    history_size: int | None = None
    lfs: LfsObjects | None = None
    git_error: GitError | None = None
    index_error: GitError | None = None
    stash_error: str | None = None
    only_unpushed: bool = False
    unpushed_commits: int | None = None
    problems: list[Notice] = field(default_factory=list)
    record: GitRecord | None = None
    nested: list[NestedPlan] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.problems or self.checkout_problems)

    @property
    def is_empty(self) -> bool:
        """Whether no Archive would have any file or commit. An older one then has more
        than a new one, so this never leads to the deletion of an Archive."""
        has_files = any(scan.files for scan in self.checkouts)
        record = self.record
        has_commits = self.git_error is not None or (
            record is not None and bool(record.refs or record.stashes or _heads(record))
        )
        return not (has_files or has_commits or self.nested)

    @property
    def checkout_problems(self) -> list[tuple[CheckoutScan, Notice]]:
        """The problems of single Checkouts, and those of nested repositories."""
        found = [(scan, it) for scan in self.checkouts for it in scan.problems]
        return found + list(self.nested_notices(lambda plan: plan.problems))

    @property
    def checkout_notes(self) -> list[tuple[CheckoutScan, Notice]]:
        found = [(scan, it) for scan in self.checkouts for it in scan.notes]
        return found + list(self.nested_notices(lambda plan: plan.project.notes))

    def nested_notices(
        self, read: Callable[[Plan], list[Notice]]
    ) -> Iterator[tuple[CheckoutScan, Notice]]:
        """What concerns a nested repository as a whole, by its place."""
        for plan in self.nested:
            for notice in read(plan):
                yield plan.outer, replace(notice, path=plan.path)

    @property
    def size_of_all_history(self) -> int:
        """The estimate for this repository and all nested ones, in bytes."""
        return sum(plan.history_size or 0 for plan in (self, *self.nested))

    @property
    def checkouts_not_looked_at(self) -> int:
        """How many Checkouts are missing, or were left out on request."""
        project = self.project
        known = len(project.checkouts) + len(project.missing)
        return known - len(self.checkouts)

    @property
    def all_lfs(self) -> list[LfsObjects]:
        """What this repository and the nested ones need of Git LFS."""
        return [it.lfs for it in (self, *self.nested) if it.lfs is not None]

    def lfs_objects(self, cut_off: Layer = HISTORY) -> list[LfsObject]:
        """The Git LFS objects that the history has with a Cut-off, also that of nested
        repositories."""
        return [item for lfs in self.all_lfs for item in lfs.to_save(cut_off)]

    def lfs_size(self, cut_off: Layer = HISTORY) -> int:
        return sum(item.size for item in self.lfs_objects(cut_off))

    @property
    def checkouts_by_name(self) -> dict[str | None, CheckoutScan]:
        """The Checkouts whose files the plan has, by git's name for the worktree."""
        return {scan.worktree: scan for scan in self.checkouts}

    @property
    def unchanged_files(self) -> int:
        """How many files need no copy, because the history has them."""
        return sum(
            file.assignment.layer == HISTORY.name
            for scan in self.checkouts
            for file in scan.files
        )

    def layer_totals(self) -> list[LayerTotal]:
        files: Counter[str] = Counter()
        sizes: Counter[str] = Counter({HISTORY.name: self.size_of_all_history})
        for scan in self.checkouts:
            for file in scan.files:
                name = file.assignment.layer
                if name != HISTORY.name:
                    files[name] += 1
                    sizes[name] += file.facts.size
        totals: list[LayerTotal] = []
        size_through = 0
        for layer in LAYERS:
            size = sizes[layer.name]
            size_through += size
            if layer == HISTORY:
                size += self.lfs_size()
            through = size_through + self.lfs_size(layer)
            totals.append(LayerTotal(layer, files[layer.name], size, through))
        return totals


@dataclass
class NestedPlan(Plan):
    """The history of a nested repository, and its Checkouts by themselves.

    `outer` is the Checkout of the Project that it is in, and `path` the place there.
    One without a Checkout is what git keeps of a submodule that isn't checked out, or a
    bare repository.
    """

    outer: CheckoutScan = field(kw_only=True)
    path: str = field(kw_only=True)

    @property
    def name(self) -> str:
        """The name of its directory, or one that a directory can have."""
        name = os.path.basename(self.path)
        return "repository" if is_git_name(name) or name == ".." else name

    @property
    def leaves_out_pushed(self) -> bool:
        """Whether an Archive leaves out what is on a remote. Without remote-tracking
        branches, nothing is known to be there."""
        return self.history_form is HistoryForm.UNPUSHED_OBJECTS

    @property
    def urgency(self) -> tuple[bool, bool, bool]:
        """Sorts those with something that may be only here first."""
        return (
            self.git_error is None,
            self.leaves_out_pushed,
            not self.may_be_only_here,
        )

    @property
    def may_be_only_here(self) -> bool:
        """Whether its git directory has anything that isn't known to be on a remote."""
        return not self.leaves_out_pushed or bool(
            self.unpushed_commits or self.history_size
        )


def plan_project(
    path: Path | Project,
    *,
    rules: Rules | None = None,
    include_worktrees: bool = True,
    git_errors: Mapping[Path, GitError] = {},
) -> Plan:
    """Plan a backup of a Project, or of the one that a path belongs to.

    `rules` take the place of the Project's own. Without `include_worktrees`, the files
    of linked worktrees are left out, but the history still covers their commits and
    staged content. `git_errors` are for repositories that count as ones that git can't
    use, by their git directory.

    Raises ProjectError if `path` can't be read at all, and RulesError if the Rules
    can't be used. Anything less is a problem in the plan.
    """
    project = path if isinstance(path, Project) else resolve_project(path)
    if rules is None:
        rules = load_rules(project.root)
        project.notes.extend(unused_ignore_file(project.root))
    missing = [
        checkout
        for checkout in project.missing
        if include_worktrees or checkout.worktree is None
    ]
    problems = [*project.problems, *map(_missing_checkout, missing)]
    plan = Plan(project, rules, [], problems=problems)
    plan.only_unpushed = _only_unpushed(project)
    _add_history(plan, git_errors)
    _add_note_on_history(plan)
    _add_note_on_surrounding_repository(project)
    found: list[tuple[CheckoutScan, NestedCheckout]] = []
    for checkout in project.checkouts:
        if checkout.worktree is not None and not include_worktrees:
            continue
        full = scan_with_nested(
            checkout.path,
            rules,
            directory=checkout_directory(checkout.worktree),
            worktree=checkout.worktree,
            leave_out=project.separate_directories,
            without_git=None if plan.git_error is None else GitState.NO_GIT,
            git_errors=git_errors,
        )
        plan.checkouts.append(full.scan)
        found += [(full.scan, nested) for nested in full.nested]
    if plan.index_error is not None and not any(
        scan.git_failed for scan in plan.checkouts
    ):
        plan.problems.append(_index_not_saved(plan.index_error))
    plan.nested = _plan_nested(plan, found, git_errors)
    if found_later := _errors_after_scan(plan.nested, git_errors):
        # The Archive must have the files that a scan has left to the history.
        return plan_project(
            project,
            rules=rules,
            include_worktrees=include_worktrees,
            git_errors={**git_errors, **found_later},
        )
    _add_lfs_objects(plan)
    if plan.is_empty:
        _add_emptiness(plan)
    return plan


def _heads(record: GitRecord) -> list[str]:
    heads = (record.head, *record.worktree_heads.values())
    return [head.commit for head in heads if head.commit is not None]


def _add_emptiness(plan: Plan) -> None:
    """A new repository is empty, but nobody backs up an empty directory on purpose."""
    if plan.project.is_repository:
        message = "there is nothing here to save: it has no commits and no files"
        _add_note(plan.project, Notice(NOTHING_TO_SAVE, "", message))
        return
    message = (
        "there is nothing here to save: the directory is empty, or everything in it is "
        "Ignored. If its files are on another drive, check that it is mounted"
    )
    plan.problems.append(Notice(NOTHING_TO_SAVE, "", message))


def _index_not_saved(error: GitError) -> Notice:
    return Notice(GIT_STATE, "", f"staged content isn't saved: {error}")


# Nested repositories.


def _plan_nested(
    plan: Plan,
    found: list[tuple[CheckoutScan, NestedCheckout]],
    git_errors: Mapping[Path, GitError],
) -> list[NestedPlan]:
    """Plan each nested repository once, and the submodules that aren't checked out."""
    groups: dict[Path, list[tuple[CheckoutScan, NestedCheckout]]] = {}
    for scan, nested in found:
        git_directory = nested.project.git_directory
        # A worktree of the Project itself can be here if it was moved.
        if git_directory is not None and git_directory != plan.project.git_directory:
            groups.setdefault(git_directory, []).append((scan, nested))
    plans = [_nested_plan(plan.rules, group) for group in groups.values()]

    to_search = [plan, *plans]
    known = set(groups)
    while to_search:
        absent = [
            found
            for around in to_search
            for found in _submodules_without_checkout(plan, around, known)
        ]
        known |= {item.project.root for item in absent}
        plans += absent
        to_search = absent
    for nested in plans:
        _add_history(nested, git_errors)
        if nested.index_error is not None and not any(
            scan.git_failed for scan in nested.checkouts
        ):
            nested.problems.append(_index_not_saved(nested.index_error))
    kept = [
        nested
        for nested in plans
        if nested.project.root not in known - set(groups) or nested.may_be_only_here
    ]
    return sorted(kept, key=lambda nested: (nested.outer.worktree or "", nested.path))


def _errors_after_scan(
    nested: list[NestedPlan], known: Mapping[Path, GitError]
) -> dict[Path, GitError]:
    """Why git can't use the repositories whose files were assigned as if it could, by
    their git directory. An object that is missing shows only in the history. Those in
    `known` are left out, since planning again would change nothing."""
    return {
        plan.project.git_directory: plan.git_error
        for plan in nested
        if plan.git_error is not None
        and plan.project.git_directory is not None
        and plan.project.git_directory not in known
        and not all(scan.git_failed for scan in plan.checkouts)
    }


def _nested_plan(
    rules: Rules, group: list[tuple[CheckoutScan, NestedCheckout]]
) -> NestedPlan:
    """The plan of a repository from its Checkouts inside the Project."""
    project = combine_projects([nested.project for _, nested in group])
    scans = [nested.scan for _, nested in group if nested.scan and nested.is_known]
    inside = {scan.worktree for scan in scans}
    is_bare_here = any(nested.scan is None for _, nested in group)
    outer, place = next(
        ((scan, it) for scan, it in group if it.scan and it.scan.worktree is None),
        group[0],
    )
    notes = project.notes
    if project.root != project.git_directory:
        # A scan has the files beside the repository, but not those in its directory.
        notes = [note for note in notes if note.code != OUTSIDE_CHECKOUTS]
    if project.main is not None and None not in inside:
        notes.append(_outside(project.main.path, "main checkout"))
    notes += [
        _outside(item.path, f"worktree {display_path(item.worktree or '')}")
        for item in project.worktrees
        if item.worktree not in inside
    ]
    problems = [it for it in project.problems if it.code != UNLISTED_CHECKOUT]
    problems += [
        _missing_checkout(item) for item in project.missing if item.worktree is not None
    ]
    if None not in inside and not (is_bare_here or project.is_bare):
        assert project.git_directory is not None
        project = _without_main(project, project.git_directory)
    project.notes = notes
    # With more than one, a record may lack the worktrees that the others know of.
    return NestedPlan(
        project,
        rules,
        scans,
        problems=problems,
        record=place.record if len(group) == 1 else None,
        outer=outer,
        path=place.path,
    )


def _outside(path: Path, what: str) -> Notice:
    message = (
        f"its {what} is outside of the Project, in {display_path(str(path))}. The "
        "files there aren't saved"
    )
    return Notice(OUTSIDE_PROJECT, "", message)


def _without_main(project: Project, git_directory: Path) -> Project:
    """The same repository as a bare one, because its main checkout isn't here."""
    missing = [item for item in project.missing if item.worktree is not None]
    return replace(project, root=git_directory, main=None, missing=missing)


def _submodules_without_checkout(
    plan: Plan, around: Plan, known: Collection[Path]
) -> Iterator[NestedPlan]:
    """What a repository still has of submodules that aren't checked out here."""
    source = around.project.git_directory
    if source is None or not plan.checkouts:
        return
    for directory in submodule_git_directories(source):
        if directory in known:
            continue
        try:
            project = resolve_project(directory)
        except ProjectError:
            continue
        roots = [scan.root for scan in plan.checkouts]
        refuse_cache_in(project, [*roots, *plan.project.separate_directories])
        outer = _checkout_around(plan, around, directory)
        was_at = project.main or next(
            (item for item in project.missing if item.worktree is None), None
        )
        if was_at is not None and _is_left_out(plan, was_at.path):
            continue
        project = _without_main(project, directory)
        path = os.path.relpath(directory, outer.root)
        yield NestedPlan(project, plan.rules, [], outer=outer, path=path)


def _checkout_around(plan: Plan, around: Plan, directory: Path) -> CheckoutScan:
    """The Checkout of the Project that a submodule was in, or else the first one."""
    if isinstance(around, NestedPlan):
        return around.outer
    parts = directory.relative_to(around.project.git_directory or directory).parts
    worktree = parts[1] if parts[:1] == ("worktrees",) else None
    return next(
        (scan for scan in plan.checkouts if scan.worktree == worktree),
        plan.checkouts[0],
    )


def _is_left_out(plan: Plan, path: Path | None) -> bool:
    """Whether a Rule says `never` about a path in a Checkout."""
    for scan in plan.checkouts:
        if path is not None and scan.root in path.parents:
            inside = str(path.relative_to(scan.root))
            rule = plan.rules.match(inside, is_directory=True)
            return rule is not None and rule.layer is None
    return False


def _add_lfs_objects(plan: Plan) -> None:
    """Find what each repository needs of Git LFS. An Archive has the files of all
    Checkouts, so any of them can supply it."""
    found = [it for it in (plan, *plan.nested) if _find_lfs_objects(it)]
    if not found:
        return
    copies = count_copies(file for scan in plan.checkouts for file in scan.files)
    for repository in found:
        lfs = repository.lfs
        assert lfs is not None
        lfs.copies = copies
        notice = lfs.problem()
        if notice is not None and lfs.may_be_on_remote:
            _add_note(repository.project, notice)
        elif notice is not None:
            repository.problems.append(notice)


def _find_lfs_objects(plan: Plan) -> bool:
    """Fill in `lfs`, and return whether there is a store or a filter of Git LFS."""
    git_directory = plan.project.git_directory
    if git_directory is None or plan.git_error is not None:
        return False
    if isinstance(plan, NestedPlan) and not (
        plan.may_be_only_here or _has_state_files(git_directory)
    ):
        return False  # The remote has everything, and there can be hundreds of these.
    try:
        plan.lfs = find_lfs_objects(git_directory)
    except GitError as exc:
        message = (
            "some Git LFS objects may not be saved, because git can't say which have "
            f"to be: {exc}"
        )
        plan.problems.append(Notice(LFS_NOT_SAVED, "", message))
    return plan.lfs is not None


def _has_state_files(git_directory: Path) -> bool:
    """Whether an operation in progress may name commits that no ref leads to."""
    directories = git_directories(git_directory).values()
    names = (*STATE_FILES, *STATE_DIRECTORIES)
    return any((item / name).exists() for item in directories for name in names)


def unused_ignore_file(directory: Path) -> list[Notice]:
    """A note if the ignore file of an older version is there beside the Rules file."""
    message = unused_file_message(directory, RULES_FILE_NAME)
    return [Notice(UNUSED_IGNORE_FILE, "", message)] if message else []


def _missing_checkout(checkout: MissingCheckout) -> Notice:
    where = f" at {display_path(str(checkout.path))}" if checkout.path else ""
    reason = checkout.reason
    if checkout.worktree is None:
        message = (
            f"missing main checkout{where}: its files can't be saved, because "
            f"{reason}. Any Rules in it aren't applied"
        )
        return Notice(MISSING_MAIN_CHECKOUT, "", message)
    name = display_path(checkout.worktree)
    message = (
        f"missing worktree {name}{where}: its files can't be saved, because {reason}"
    )
    return Notice(MISSING_WORKTREE, "", message)


def _only_unpushed(project: Project) -> bool:
    try:
        return load_project_settings(project.root).only_unpushed
    except ConfigError as exc:
        message = f"{exc}, so its settings for this Project aren't used"
        _add_note(project, Notice(CONFIG_UNUSABLE, "", message))
        return False


def _add_note_on_history(plan: Plan) -> None:
    if not plan.only_unpushed or not plan.project.is_repository:
        return
    form = plan.history_form
    if form is HistoryForm.UNPUSHED_COMMITS:
        message = (
            "the history has only the commits that are on no remote, as of the last "
            f"fetch or push, because {config_file()} says so. A restore needs the "
            "remote for the others"
        )
        _add_note(plan.project, Notice(ONLY_UNPUSHED, "", message))
        return
    reason = {
        HistoryForm.BUNDLE: "no remote with a URL has remote-tracking branches here",
        HistoryForm.OBJECT_FILES: "this is a shallow or partial clone",
    }.get(form, "git can't use the repository")
    message = f"`only_unpushed_commits` has no effect, because {reason}"
    _add_note(plan.project, Notice(SETTING_UNUSED, "", message))


def _add_note_on_surrounding_repository(project: Project) -> None:
    """Say that a plain directory has history elsewhere, which isn't saved with it."""
    if project.is_repository:
        return
    around = find_surrounding_repository(project.root)
    if around is None:
        return
    number, them = around.unpushed_commits, "them"
    if number is None:
        commits = (
            "git can't count the commits on no remote that change files in the "
            "directory"
        )
    else:
        verb = "changes" if number == 1 else "change"
        commits = (
            f"{count(number, 'commit')} on no remote {verb} files in the directory"
        )
        them = {0: "its history", 1: "that commit"}.get(number, "them")
    message = (
        "this directory is part of the git repository in "
        f"{display_path(str(around.path))}, whose history isn't saved with it. "
        f"{commits[0].upper()}{commits[1:]}. Back up the repository to save {them}"
    )
    _add_note(project, Notice(INSIDE_REPOSITORY, "", message))


def _add_note(project: Project, note: Notice) -> None:
    # A Project can be planned more than once.
    if note not in project.notes:
        project.notes.append(note)


def _may_have_staged_content(plan: Plan) -> bool:
    """False only if a scan of every Checkout found none."""
    scans = plan.checkouts
    return plan.checkouts_not_looked_at > 0 or any(
        scan.has_staged_content or scan.git_failed for scan in scans
    )


def _add_history(plan: Plan, git_errors: Mapping[Path, GitError]) -> None:
    project = plan.project
    git_directory = project.git_directory
    if git_directory is None:
        return
    record = plan.record or try_git_record(project)
    git_error = git_errors.get(git_directory) or project.git_error
    if git_error is None and record is not None:
        try:
            form = history_form(
                record,
                only_unpushed=plan.only_unpushed,
                is_nested=isinstance(plan, NestedPlan),
            )
            size, index_error, unpushed = 0, None, 0
            if _may_have_staged_content(plan) or not has_only_pushed_content(
                git_directory, record, form
            ):
                size, index_error = estimate_history_size(git_directory, record, form)
                unpushed = count_unpushed_commits(git_directory)
            plan.record, plan.unpushed_commits = record, unpushed
            plan.history_form, plan.history_size = form, size
            plan.index_error = index_error
            plan.stash_error = stash_list_error(git_directory)
            if plan.stash_error is not None:
                message = f"older stashes may be missing, because {plan.stash_error}"
                plan.problems.append(Notice(GIT_STATE, "", message))
            return
        except GitError as exc:
            git_error = exc
    plan.git_error = git_error
    plan.history_form = HistoryForm.GIT_DIRECTORY
    if project.root == git_directory:
        # The copy has what else is in the directory of a bare repository.
        project.notes = [it for it in project.notes if it.code != OUTSIDE_CHECKOUTS]
    leave_out = project.separate_directories
    plan.history_size = git_directory_size(git_directory, leave_out)
    message = (
        "all files are split by size, and an Archive that includes history has a copy "
        f"of the git directory. git failed: {git_error}"
    )
    plan.problems.append(Notice(GIT_FAILED, "", message))
