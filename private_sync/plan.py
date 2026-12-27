"""Decide what a backup of a Project contains."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.checkout import (
    GIT_FAILED,
    CheckoutScan,
    Notice,
    git_failure,
    scan_checkout,
)
from private_sync.config import ConfigError, load_project_settings
from private_sync.git_directory_copy import git_directory_size
from private_sync.git_history import read_git_record
from private_sync.git_status import GitError
from private_sync.history import (
    HistoryForm,
    count_unpushed_commits,
    estimate_history_size,
    history_form,
)
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.lfs_objects import LFS_NOT_SAVED, LfsObjects, find_lfs_objects
from private_sync.old_ignore_file import unused_file_message
from private_sync.paths import display_path
from private_sync.project import MissingCheckout, Project, resolve_project
from private_sync.rules import RULES_FILE_NAME, Rules, load_rules
from private_sync.saved_state import GIT_STATE
from private_sync.user_directories import config_file

MISSING_WORKTREE = "missing-worktree"
MISSING_MAIN_CHECKOUT = "missing-main-checkout"
UNUSED_IGNORE_FILE = "unused-ignore-file"
CONFIG_UNUSABLE = "config-unusable"
ONLY_UNPUSHED = "only-unpushed-commits"
SETTING_UNUSED = "setting-without-effect"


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
    read staged content in one that it can use. `unpushed_commits` is None if git
    couldn't count them. `problems` are about the Project as a whole, and each Checkout
    has its own as well.
    """

    project: Project
    rules: Rules
    checkouts: list[CheckoutScan]
    history_form: HistoryForm | None = None
    history_size: int | None = None
    lfs: LfsObjects | None = None
    git_error: GitError | None = None
    index_error: GitError | None = None
    only_unpushed: bool = False
    unpushed_commits: int | None = None
    problems: list[Notice] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.problems) or any(scan.problems for scan in self.checkouts)

    @property
    def checkouts_not_looked_at(self) -> int:
        """How many Checkouts are missing, or were left out on request."""
        project = self.project
        known = len(project.checkouts) + len(project.missing)
        return known - len(self.checkouts)

    def lfs_size(self, cut_off: Layer = HISTORY) -> int:
        """The bytes of Git LFS objects that the history has with a Cut-off."""
        objects = self.lfs.to_save(cut_off) if self.lfs is not None else []
        return sum(item.size for item in objects)

    def layer_totals(self) -> list[LayerTotal]:
        files: Counter[str] = Counter()
        sizes: Counter[str] = Counter({HISTORY.name: self.history_size or 0})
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


def plan_project(
    path: Path | Project,
    *,
    rules: Rules | None = None,
    include_worktrees: bool = True,
    git_error: GitError | None = None,
) -> Plan:
    """Plan a backup of a Project, or of the one that a path belongs to.

    `rules` take the place of the Project's own. Without `include_worktrees`, the files
    of linked worktrees are left out, but the history still covers their commits and
    staged content. With `git_error`, the repository counts as one that git can't use.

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
    _add_history(plan, git_error)
    _add_note_on_history(plan)
    plan.checkouts = [
        scan_checkout(
            checkout.path,
            rules,
            worktree=checkout.worktree,
            leave_out=project.separate_directories,
            asks_git=plan.git_error is None,
        )
        for checkout in project.checkouts
        if include_worktrees or checkout.worktree is None
    ]
    _add_lfs_objects(plan)
    if plan.index_error is not None and not any(
        scan.git_failed for scan in plan.checkouts
    ):
        message = f"staged content isn't saved: {plan.index_error}"
        plan.problems.append(Notice(GIT_STATE, "", message))
    return plan


def _add_lfs_objects(plan: Plan) -> None:
    git_directory = plan.project.git_directory
    if git_directory is None or plan.git_error is not None:
        return
    try:
        plan.lfs = find_lfs_objects(git_directory)
    except GitError as exc:
        message = f"git can't say which Git LFS objects have to be saved: {exc}"
        plan.problems.append(Notice(LFS_NOT_SAVED, "", message))
        return
    if plan.lfs is None:
        return
    for scan in plan.checkouts:
        plan.lfs.add_copies(scan.files)
    notice = plan.lfs.problem()
    if notice is not None and plan.lfs.may_be_on_remote:
        _add_note(plan.project, notice)
    elif notice is not None:
        plan.problems.append(notice)


def unused_ignore_file(directory: Path) -> list[Notice]:
    """A note if the ignore file of an older version is there beside the Rules file."""
    message = unused_file_message(directory, RULES_FILE_NAME)
    return [Notice(UNUSED_IGNORE_FILE, "", message)] if message else []


def _missing_checkout(checkout: MissingCheckout) -> Notice:
    where = f" at {display_path(str(checkout.path))}" if checkout.path else ""
    reason = checkout.reason
    if checkout.worktree is None:
        reason += ". Any Rules in it aren't applied"
        message = f"missing main checkout{where}: {reason}"
        return Notice(MISSING_MAIN_CHECKOUT, "", message)
    name = display_path(checkout.worktree)
    message = f"missing worktree {name}{where}: {reason}"
    return Notice(MISSING_WORKTREE, "", message)


def find_git_error(project: Project) -> GitError | None:
    """What git says if it can't use a repository, without a search for lost objects."""
    if project.git_directory is None or project.git_error is not None:
        return project.git_error
    try:
        read_git_record(project)
    except GitError as exc:
        return exc
    return None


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


def _add_note(project: Project, note: Notice) -> None:
    # A Project can be planned more than once.
    if note not in project.notes:
        project.notes.append(note)


def _add_history(plan: Plan, git_error: GitError | None) -> None:
    project = plan.project
    git_directory = project.git_directory
    if git_directory is None:
        return
    git_error = git_error or find_git_error(project)
    if git_error is None:
        try:
            form = history_form(git_directory, only_unpushed=plan.only_unpushed)
            size, index_error = estimate_history_size(git_directory, form)
            plan.unpushed_commits = count_unpushed_commits(git_directory)
            plan.history_form, plan.history_size = form, size
            plan.index_error = index_error
            return
        except GitError as exc:
            git_error = exc
    plan.git_error = git_error
    plan.history_form = HistoryForm.GIT_DIRECTORY
    leave_out = project.separate_directories
    plan.history_size = git_directory_size(git_directory, leave_out)
    message = (
        f"{git_failure(git_error).message}. A backup copies the git directory as it "
        "is, and splits all files by size"
    )
    plan.problems.append(Notice(GIT_FAILED, "", message))
