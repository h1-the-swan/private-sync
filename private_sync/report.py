"""Render a plan as text for people."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from private_sync.backup_record import Backup
from private_sync.checkout import CheckoutScan, IgnoredPath, Notice, ScannedFile
from private_sync.explain import Explanation
from private_sync.layers import (
    HISTORY,
    LAYERS,
    NEVER,
    Assignment,
    GitState,
    layers_from,
)
from private_sync.paths import display_path
from private_sync.plan import Plan
from private_sync.project import Project
from private_sync.user_directories import config_file

_MAX_IGNORED = 10
_MAX_NOTICES = 20


def format_size(size: int) -> str:
    """Bytes in binary units, so 1 KB is 1,024 bytes."""
    if size < 1024:
        return f"{size} B"
    amount = float(size)
    for unit in ("KB", "MB", "GB"):
        amount /= 1024
        if amount < 1024:
            return f"{amount:.1f} {unit}"
    return f"{amount / 1024:.1f} TB"


def render_plan(plan: Plan) -> str:
    project = plan.project
    lines = [_project_line(project)]
    if project.is_repository:
        lines += _project_facts(plan)
    lines += ["", *_layer_table(plan)]
    if project.is_repository:
        lines += ["", *_history_explanation(plan)]
    lines += _ignored([path for scan in plan.checkouts for path in scan.ignored])
    notes = [(scan, note) for scan in plan.checkouts for note in scan.notes]
    lines += _notices("Notes", project.notes, notes)
    problems = [(scan, problem) for scan in plan.checkouts for problem in scan.problems]
    lines += _notices(
        "Problems, which leave a backup incomplete", plan.problems, problems
    )
    return "\n".join(lines) + "\n"


def _project_line(project: Project) -> str:
    if project.is_bare:
        kind = "bare git repository"
    else:
        kind = "git repository" if project.is_repository else "plain directory"
    return f"Project: {display_path(str(project.root))} ({kind})"


def _project_facts(plan: Plan) -> list[str]:
    linked = sum(scan.worktree is not None for scan in plan.checkouts)
    left_out = len(plan.project.worktrees) - linked
    parts = ["main checkout"] if plan.project.main else []
    if linked or not (parts or left_out):
        parts.append(_count(linked, "linked worktree"))
    checkouts = " and ".join(parts) or "none"
    if left_out:
        checkouts += f" ({_count(left_out, 'linked worktree')} left out)"
    unpushed = plan.unpushed_commits
    return [
        f"Checkouts: {checkouts}",
        f"Commits on no remote: {'unknown' if unpushed is None else f'{unpushed:,}'}",
    ]


def _count(number: int, noun: str) -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


def _layer_table(plan: Plan) -> list[str]:
    rows = [("Layer", "Files", "Size", "Total so far")]
    estimated = False
    for total in plan.layer_totals():
        files, size = str(total.files), format_size(total.size)
        if total.layer == HISTORY:
            estimated = plan.history_size is not None
            files, size = "-", f"~{size}" if estimated else "-"
        through = ("~" if estimated else "") + format_size(total.size_through)
        rows.append((total.layer.name, files, size, through))
    return [
        f"{name:<17}{files:>9}  {size:>11}  {through:>12}"
        for name, files, size, through in rows
    ]


def _history_explanation(plan: Plan) -> list[str]:
    unchanged = sum(
        file.assignment.layer == HISTORY.name
        for scan in plan.checkouts
        for file in scan.files
    )
    files = _count(unchanged, "tracked and unchanged file")
    return [
        "~ marks an estimate. The size of history is what git's objects take on disk.",
        f"history also covers {files}.",
    ]


def _ignored(ignored: list[IgnoredPath]) -> list[str]:
    if not ignored:
        return []
    rules = Counter(_rule_text(path.assignment) for path in ignored)
    by_rule = ", ".join(f"{rule} ({count:,})" for rule, count in sorted(rules.items()))
    lines = ["", f"Ignored, and in no Layer: {by_rule}"]
    # The same path tends to be Ignored in every Checkout. The most common come first.
    paths = sorted(
        Counter(path.path for path in ignored).items(),
        key=lambda item: (-item[1], item[0]),
    )
    for path, checkouts in paths[:_MAX_IGNORED]:
        lines.append(f"  {display_path(path)}{_in_checkouts(checkouts)}")
    if len(paths) > _MAX_IGNORED:
        lines.append(f"  and {len(paths) - _MAX_IGNORED:,} more")
    return lines


def _rule_text(assignment: Assignment) -> str:
    """The pattern that decided an assignment, and its line if it is from a Rule."""
    pattern = display_path(assignment.rule or "")
    if assignment.rule_line is None:
        return pattern
    layer = assignment.layer or NEVER
    return f"line {assignment.rule_line}: {layer} {pattern}"


def _in_checkouts(number: int) -> str:
    return f" (in {number:,} Checkouts)" if number > 1 else ""


def _notices(
    title: str,
    of_project: Iterable[Notice],
    of_checkouts: Iterable[tuple[CheckoutScan, Notice]],
) -> list[str]:
    """A section of notices, where the same one in several Checkouts takes one line."""
    places: dict[Notice, list[CheckoutScan]] = {}
    for scan, notice in of_checkouts:
        places.setdefault(notice, []).append(scan)

    lines = [_notice("", notice) for notice in of_project]
    for notice, scans in places.items():
        path = display_path(notice.path) if notice.path else ""
        if len(scans) > 1:
            where = (path or "all files") + _in_checkouts(len(scans))
        elif scans[0].worktree is not None:
            name = f"worktree {display_path(scans[0].worktree)}"
            where = f"{name}, {path}" if path else name
        else:
            where = path
        lines.append(_notice(where, notice))
    if len(lines) > _MAX_NOTICES:
        more = len(lines) - _MAX_NOTICES
        lines = [*lines[:_MAX_NOTICES], f"  and {more:,} more"]
    return ["", f"{title}:", *lines] if lines else []


def _notice(where: str, notice: Notice) -> str:
    message = notice.message.replace("\n", "\n    ")
    return f"  {where}: {message}" if where else f"  {message}"


def render_explanation(explanation: Explanation) -> str:
    path = f"{explanation.path or '.'}{'/' if explanation.is_directory else ''}"
    lines = [_project_line(explanation.project)]
    checkout = explanation.checkout
    if checkout.worktree is not None:
        name = display_path(checkout.worktree)
        lines.append(f"Checkout: worktree {name}, {display_path(str(checkout.path))}")
    elif explanation.project.is_repository:
        lines.append("Checkout: main checkout")
    lines.append(f"Path: {display_path(path)}")
    file = explanation.file
    if file is not None:
        lines.append(f"Size: {format_size(file.facts.size)}")
        if file.facts.git_state is not GitState.NO_GIT:
            lines.append(f"Git state: {file.facts.git_state}")
    lines += _explained_layer(explanation)
    if file is not None and file.facts.rule and file.assignment.rule is None:
        rule = _rule_source(explanation, file.facts.rule.line, str(file.facts.rule))
        lines.append(
            f"Note: {rule} matches it too, but a Rule can't take a file out of history"
        )
    if explanation.files:
        if explanation.assignment is not None:
            lines += ["", "Rules or git still keep these files in it:"]
        lines += ["", *_reason_table(explanation)]
    lines += _ignored(explanation.ignored)
    lines += _notices("Notes", explanation.notes, [])
    lines += _notices(
        "Problems, which leave a backup incomplete", explanation.problems, []
    )
    return "\n".join(lines) + "\n"


def render_backup(backup: Backup) -> str:
    project = backup.plan.project
    lines = [
        _project_line(project),
        f"Archive: {display_path(str(backup.path))}",
        f"Size: {format_size(backup.size)}",
        f"Layers: {', '.join(layer.name for layer in backup.layers)}",
    ]
    totals = {total.layer: total for total in backup.plan.layer_totals()}
    for layer in backup.layers_left_out:
        total = totals[layer]
        files = "" if layer == HISTORY else f"{_count(total.files, 'file')}, "
        lines.append(f"Left out: {layer.name} ({files}{format_size(total.size)})")
    if project.is_repository:
        lines.append(
            "Not saved yet: stashes, staged content and other git state, as listed in "
            "NOT-INCLUDED.md in the Archive"
        )
    lines += _notices("Notes", project.notes, backup.notes)
    lines += _notices(
        "Problems, which leave the Archive incomplete",
        backup.plan.problems,
        backup.problems,
    )
    return "\n".join(lines) + "\n"


def render_key_pair(path: Path, public_key: str) -> str:
    where = display_path(str(path))
    return f"""\
Private key: written to {where}

Move it to a place away from this computer, such as a password manager, and keep a
second copy. Without it, no Archive can be opened. Making Archives doesn't need it.

Public key:
{public_key}

Line for {config_file()}, above the first [targets...] line:
public_key = "{public_key}"

Keep the public key private too, and don't store it next to your Archives. It can't open
them, but anyone who has it could replace an Archive with a fake one.
"""


def _explained_layer(explanation: Explanation) -> list[str]:
    assignment = explanation.assignment
    if assignment is not None:
        layer = assignment.layer or "none, because it is Ignored"
        cut_offs = ", ".join(found.name for found in layers_from(assignment.layer))
        return [
            f"Layer: {layer}",
            f"Reason: {_reason(explanation, assignment)}",
            f"Cut-offs that include it: {cut_offs or 'none'}",
        ]
    if explanation.is_special_file:
        return ["Layer: none, because it is a socket, pipe or device"]
    if explanation.files:
        return [
            "A Cut-off includes the files of its Layer and of all Layers before it."
        ]
    if explanation.ignored:
        return ["Layer: none, because everything in it is Ignored"]
    return ["Layer: none, because it holds no files that can be saved"]


def _reason(explanation: Explanation, assignment: Assignment) -> str:
    if assignment.rule is None:
        return assignment.reason
    if assignment.rule_line is None:
        return f"{assignment.reason}: {display_path(assignment.rule)}"
    rule = f"{assignment.layer or NEVER} {assignment.rule}"
    return _rule_source(explanation, assignment.rule_line, rule)


def _rule_source(explanation: Explanation, line: int, rule: str) -> str:
    return f"line {line} of {explanation.rules.source}: {display_path(rule)}"


def _reason_table(explanation: Explanation) -> list[str]:
    """The files of a directory, counted by Layer and reason."""
    groups: dict[tuple[str | None, str], list[ScannedFile]] = {}
    for file in explanation.files:
        reason = _reason(explanation, file.assignment)
        groups.setdefault((file.assignment.layer, reason), []).append(file)
    order = [layer.name for layer in LAYERS]
    lines = [f"{'Layer':<17}{'Files':>9}  {'Size':>11}  Reason"]
    for layer, reason in sorted(groups, key=lambda key: (order.index(key[0]), key[1])):
        files = groups[layer, reason]
        size = format_size(sum(file.facts.size for file in files))
        lines.append(f"{layer:<17}{len(files):>9}  {size:>11}  {reason}")
    return lines
