"""Render a plan as text for people."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from private_sync.checkout import IgnoredPath, Notice, ScannedFile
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

_MAX_IGNORED = 10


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
    is_repository = plan.history_size is not None
    kind = "git repository" if is_repository else "plain directory"
    lines = [f"Project: {display_path(str(plan.root))} ({kind})", ""]
    lines += _layer_table(plan)
    if is_repository:
        lines += ["", *_history_explanation(plan)]
    lines += _ignored([path for scan in plan.checkouts for path in scan.ignored])
    lines += _notices("Notes", (note for scan in plan.checkouts for note in scan.notes))
    problems = [*plan.problems, *(p for scan in plan.checkouts for p in scan.problems)]
    lines += _notices("Problems, which leave a backup incomplete", problems)
    return "\n".join(lines) + "\n"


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
    files = "file" if unchanged == 1 else "files"
    return [
        "~ marks an estimate. The size of history is what git's objects take on disk.",
        f"history also covers {unchanged:,} tracked and unchanged {files}.",
    ]


def _ignored(ignored: list[IgnoredPath]) -> list[str]:
    if not ignored:
        return []
    rules = Counter(_rule_text(path.assignment) for path in ignored)
    by_rule = ", ".join(f"{rule} ({count:,})" for rule, count in sorted(rules.items()))
    lines = ["", f"Ignored, and in no Layer: {by_rule}"]
    lines += [f"  {display_path(path.path)}" for path in ignored[:_MAX_IGNORED]]
    if len(ignored) > _MAX_IGNORED:
        lines.append(f"  and {len(ignored) - _MAX_IGNORED:,} more")
    return lines


def _rule_text(assignment: Assignment) -> str:
    """The pattern that decided an assignment, and its line if it is from a Rule."""
    pattern = display_path(assignment.rule or "")
    if assignment.rule_line is None:
        return pattern
    layer = assignment.layer or NEVER
    return f"line {assignment.rule_line}: {layer} {pattern}"


def _notices(title: str, notices: Iterable[Notice]) -> list[str]:
    lines: list[str] = []
    for notice in notices:
        message = notice.message.replace("\n", "\n    ")
        where = f"{display_path(notice.path)}: " if notice.path else ""
        lines.append(f"  {where}{message}")
    return ["", f"{title}:", *lines] if lines else []


def render_explanation(explanation: Explanation) -> str:
    scan = explanation.scan
    kind = "git repository" if scan.is_repository else "plain directory"
    path = f"{explanation.path or '.'}{'/' if explanation.is_directory else ''}"
    lines = [
        f"Project: {display_path(str(explanation.project))} ({kind})",
        f"Path: {display_path(path)}",
    ]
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
    lines += _notices("Notes", explanation.notes)
    lines += _notices("Problems, which leave a backup incomplete", explanation.problems)
    return "\n".join(lines) + "\n"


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
