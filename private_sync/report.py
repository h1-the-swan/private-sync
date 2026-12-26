"""Render a plan as text for people."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from private_sync.checkout import Notice
from private_sync.layers import HISTORY, NEVER, Assignment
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
    lines += _ignored(plan)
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


def _ignored(plan: Plan) -> list[str]:
    ignored = [path for scan in plan.checkouts for path in scan.ignored]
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
