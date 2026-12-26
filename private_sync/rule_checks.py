"""Find Rules that change nothing in a plan."""

from __future__ import annotations

import stat
from collections.abc import Collection
from dataclasses import dataclass, replace

from private_sync.checkout import CheckoutScan, IgnoredPath
from private_sync.ignored_content import walk_ignored
from private_sync.layers import HISTORY, Rule
from private_sync.paths import display_path
from private_sync.plan import Plan
from private_sync.rules import Rules

RULE_MATCHES_NOTHING = "rule-matches-nothing"
RULE_MATCHES_ONLY_TRACKED = "rule-matches-only-tracked"
RULE_OVERRIDDEN = "rule-overridden"


@dataclass(frozen=True, slots=True)
class RuleWarning:
    """A Rule without an effect. `code` is stable, and `message` may be reworded."""

    code: str
    rule: Rule
    message: str


def check_rules(plan: Plan, separate_directories: Collection[str]) -> list[RuleWarning]:
    """Warn about each Rule that decides about no file, or only clean tracked ones.

    A scan records only the Rule that decides, so the others are compared with all paths
    here. `separate_directories` is as for `walk_ignored`.
    """
    if not plan.rules.rules:
        return []
    with_effect: set[int] = set()
    clean: set[str] = set()
    others: set[str] = set()
    ignored_directories: list[tuple[CheckoutScan, IgnoredPath]] = []
    for scan in plan.checkouts:
        for file in scan.files:
            if file.assignment.layer == HISTORY.name:
                clean.add(file.path)
            else:
                others.add(file.path)
                if file.facts.rule is not None:
                    with_effect.add(file.facts.rule.line)
        for ignored in scan.ignored:
            if ignored.path.endswith("/"):
                ignored_directories.append((scan, ignored))
            else:
                others.add(ignored.path)
                if ignored.assignment.rule_line is not None:
                    with_effect.add(ignored.assignment.rule_line)
    for scan, ignored in ignored_directories:
        line = ignored.assignment.rule_line
        if line is None or line in with_effect and ignored.path in others:
            others.add(ignored.path)
        elif _holds_files(scan, ignored.path, separate_directories):
            others.add(ignored.path)
            with_effect.add(line)

    warnings: list[RuleWarning] = []
    for rule in plan.rules.rules:
        if rule.line in with_effect:
            continue
        warning = _describe(rule, clean, others, ignored_directories)
        unseen = plan.checkouts_not_looked_at
        if unseen:
            message = f"{warning.message}. {unseen:,} "
            message += f"{'Checkout was' if unseen == 1 else 'Checkouts were'}"
            message += "n't looked at"
            warning = replace(warning, message=message)
        warnings.append(warning)
    return warnings


def _holds_files(
    scan: CheckoutScan, path: str, separate_directories: Collection[str]
) -> bool:
    """Whether an Ignored directory holds anything but clean tracked files."""
    return any(
        info is None or not stat.S_ISDIR(info.st_mode)
        for _, info in walk_ignored(scan, path, separate_directories)
    )


def _describe(
    rule: Rule,
    clean: set[str],
    others: set[str],
    ignored_directories: list[tuple[CheckoutScan, IgnoredPath]],
) -> RuleWarning:
    """Say why a Rule has no effect."""
    alone = Rules(rules=[rule])

    def matches(path: str) -> bool:
        is_directory = path.endswith("/")
        found = alone.match(path.removesuffix("/"), is_directory=is_directory)
        return found is not None

    if any(map(matches, others)):
        message = (
            "has no effect, because later Rules decide about everything it matches"
        )
        return RuleWarning(RULE_OVERRIDDEN, rule, message)
    if any(map(matches, clean)):
        message = (
            "matches only tracked files without changes. They stay in history, which a "
            "Rule can't change"
        )
        return RuleWarning(RULE_MATCHES_ONLY_TRACKED, rule, message)
    message = "matches no file"
    # A scan enters these only for a later Rule that names a Layer.
    for _, ignored in ignored_directories:
        line = ignored.assignment.rule_line
        was_searched = rule.layer is not None and (line is None or line < rule.line)
        if not was_searched and alone.may_match_below(ignored.path.removesuffix("/")):
            message += (
                f". {display_path(ignored.path)} wasn't searched, because it is Ignored"
            )
            break
    return RuleWarning(RULE_MATCHES_NOTHING, rule, message)
