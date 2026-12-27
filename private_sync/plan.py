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
from private_sync.git_status import GitError
from private_sync.history import (
    HistoryForm,
    count_unpushed_commits,
    directory_size,
    estimate_history_size,
    history_form,
)
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.old_ignore_file import unused_file_message
from private_sync.paths import display_path
from private_sync.project import MissingCheckout, Project, resolve_project
from private_sync.rules import RULES_FILE_NAME, Rules, load_rules

MISSING_WORKTREE = "missing-worktree"
MISSING_MAIN_CHECKOUT = "missing-main-checkout"
UNUSED_IGNORE_FILE = "unused-ignore-file"


@dataclass(frozen=True)
class LayerTotal:
    """The content of a Layer in bytes, and of it together with all Layers before it.

    `files` counts what is copied one by one, so it is 0 for `history`.
    """

    layer: Layer
    files: int
    size: int
    size_through: int


@dataclass
class Plan:
    """The content of a Project by Layer, over all its Checkouts.

    `history_form` is how a backup saves the history, and `history_size` is an estimate
    in bytes. Both are None for a plain directory.
    `unpushed_commits` is None if git couldn't count them. `problems` are about the
    Project as a whole, and each Checkout has its own as well.
    """

    project: Project
    rules: Rules
    checkouts: list[CheckoutScan]
    history_form: HistoryForm | None = None
    history_size: int | None = None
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
            size_through += sizes[layer.name]
            totals.append(
                LayerTotal(layer, files[layer.name], sizes[layer.name], size_through)
            )
        return totals


def plan_project(
    path: Path | Project, *, rules: Rules | None = None, include_worktrees: bool = True
) -> Plan:
    """Plan a backup of a Project, or of the one that a path belongs to.

    `rules` take the place of the Project's own. Without `include_worktrees`, the files
    of linked worktrees are left out, but the history still covers their commits and
    staged content.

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
    plan = Plan(
        project,
        rules,
        [
            scan_checkout(
                checkout.path,
                rules,
                worktree=checkout.worktree,
                leave_out=project.separate_directories,
            )
            for checkout in project.checkouts
            if include_worktrees or checkout.worktree is None
        ],
        problems=[*project.problems, *map(_missing_checkout, missing)],
    )
    if project.git_directory is not None:
        _add_history(plan, project.git_directory, project.separate_directories)
    return plan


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


def _add_history(plan: Plan, git_directory: Path, checkouts: list[Path]) -> None:
    main = plan.project.main
    main_failed = main is not None and any(
        problem.code == GIT_FAILED
        for scan in plan.checkouts
        if scan.worktree is None
        for problem in scan.problems
    )
    if not main_failed:
        try:
            form = history_form(git_directory)
            plan.unpushed_commits = count_unpushed_commits(git_directory)
            plan.history_size = estimate_history_size(git_directory, form)
            plan.history_form = form
            return
        except GitError as exc:
            plan.problems.append(git_failure(exc))
    # A backup then copies the git directory.
    plan.history_size = directory_size(git_directory, checkouts)
