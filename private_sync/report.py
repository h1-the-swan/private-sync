"""Render a plan as text for people."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from private_sync.checkout import CheckoutScan, Notice
from private_sync.layers import HISTORY
from private_sync.paths import display_path
from private_sync.plan import Plan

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
    if project.is_bare:
        kind = "bare git repository"
    else:
        kind = "git repository" if project.is_repository else "plain directory"
    lines = [f"Project: {display_path(str(project.root))} ({kind})"]
    if project.is_repository:
        lines += _project_facts(plan)
    lines += ["", *_layer_table(plan)]
    if project.is_repository:
        lines += ["", *_history_explanation(plan)]
    lines += _ignored(plan)
    notes = [(scan, note) for scan in plan.checkouts for note in scan.notes]
    lines += _notices("Notes", project.notes, notes)
    problems = [(scan, problem) for scan in plan.checkouts for problem in scan.problems]
    lines += _notices(
        "Problems, which leave a backup incomplete", plan.problems, problems
    )
    return "\n".join(lines) + "\n"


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


def _ignored(plan: Plan) -> list[str]:
    ignored = [path for scan in plan.checkouts for path in scan.ignored]
    if not ignored:
        return []
    rules = Counter(str(path.assignment.rule) for path in ignored)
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
