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
from private_sync.history import directory_size, estimate_history_size
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.paths import display_path
from private_sync.rules import Rules, load_rules


class ProjectError(Exception):
    """The path can't be used as a Project."""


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

    `history_size` is an estimate in bytes, and None for a plain directory. `problems`
    are about the Project as a whole, and each Checkout has its own as well.
    """

    root: Path
    rules: Rules
    checkouts: list[CheckoutScan]
    history_size: int | None
    problems: list[Notice] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.problems) or any(scan.problems for scan in self.checkouts)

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


def plan_project(path: Path, rules: Rules | None = None) -> Plan:
    """Plan a backup of the repository or plain directory at `path`.

    `rules` take the place of the Project's own. Raises ProjectError if the Project
    can't be read at all, and RulesError if its Rules can't be used. Anything less is a
    problem in the plan.
    """
    try:
        root = path.resolve(strict=True)
        next(root.iterdir(), None)
    except (OSError, RuntimeError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        raise ProjectError(f"can't read {display_path(str(path))}: {reason}") from exc
    if rules is None:
        rules = load_rules(root)
    scan = scan_checkout(root, rules)
    plan = Plan(root, rules, [scan], None)
    if scan.is_repository:
        _add_history(plan, scan)
    return plan


def _add_history(plan: Plan, scan: CheckoutScan) -> None:
    if not any(problem.code == GIT_FAILED for problem in scan.problems):
        try:
            plan.history_size = estimate_history_size(scan.root)
            return
        except GitError as exc:
            plan.problems.append(git_failure(exc))
    # A backup then copies the git directory.
    plan.history_size = directory_size(scan.root / ".git")
