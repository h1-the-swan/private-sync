"""Render a plan as text for people."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from private_sync.backup_record import Backup
from private_sync.checkout import CheckoutScan, IgnoredPath, Notice, ScannedFile
from private_sync.databases import SEARCH_LIMIT, Database, Databases
from private_sync.explain import Explanation
from private_sync.large_items import LEAVE_OUT, LargeItem, Saving, Suggestion
from private_sync.layers import (
    EXTRAS,
    HISTORY,
    LAYERS,
    NEVER,
    Assignment,
    GitState,
    layers_from,
)
from private_sync.paths import display_path
from private_sync.plan import Plan
from private_sync.preview import Preview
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


def render_preview(preview: Preview) -> str:
    plan = preview.plan
    project = plan.project
    lines = [_project_line(project)]
    if project.is_repository:
        lines += _project_facts(plan)
    lines += ["", *_layer_table(preview), "", *_table_explanation(plan)]
    lines += _warnings(preview)
    lines += _large_content(preview)
    lines += _databases(preview.databases, preview.top)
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


def _layer_table(preview: Preview) -> list[str]:
    plan = preview.plan
    archive_sizes = preview.archive_sizes()
    rows = [("Layer", "Files", "Size", "Total so far", "As Archive")]
    estimated = False
    for total in plan.layer_totals():
        files, size = str(total.files), format_size(total.size)
        if total.layer == HISTORY:
            estimated = plan.history_size is not None
            files, size = "-", f"~{size}" if estimated else "-"
        through = ("~" if estimated else "") + format_size(total.size_through)
        archive = f"~{format_size(archive_sizes[total.layer.name])}"
        rows.append((total.layer.name, files, size, through, archive))
    return [
        f"{name:<17}{files:>9}  {size:>11}  {through:>12}  {archive:>11}"
        for name, files, size, through, archive in rows
    ]


def _table_explanation(plan: Plan) -> list[str]:
    lines = [
        '~ marks an estimate. "As Archive" is the size of an Archive with that Layer',
        "as its Cut-off, estimated by compressing samples of each file.",
    ]
    if not plan.project.is_repository:
        return lines
    unchanged = sum(
        file.assignment.layer == HISTORY.name
        for scan in plan.checkouts
        for file in scan.files
    )
    files = _count(unchanged, "tracked and unchanged file")
    return [
        *lines,
        "The size of history is what git's objects take on disk.",
        f"history also covers {files}.",
    ]


def _warnings(preview: Preview) -> list[str]:
    lines: list[str] = []
    if preview.has_very_large_history:
        size = format_size(preview.plan.history_size or 0)
        lines.append(
            f"  history is very large (~{size}). Only the Cut-off unsaved leaves it out"
        )
    for warning in preview.rule_warnings:
        rule = display_path(str(warning.rule))
        lines.append(f"  line {warning.rule.line}: {rule} {warning.message}")
    return ["", "Warnings:", *lines] if lines else []


def _large_content(preview: Preview) -> list[str]:
    more = preview.more_large_items
    if not (preview.large_items or more):
        return []
    lines = ["", "Large content, with lines to consider for the Rules:"]
    for item in preview.large_items:
        lines += _large_item(item)
    if more:
        size = format_size(sum(item.size for item in more))
        lines.append(f"  and {len(more):,} more, {size} in all")
    if any(item.suggestions for item in preview.large_items):
        lines += [
            "Each saving is for that line alone, with the compressed estimate in "
            "brackets.",
            "A Cut-off that isn't named saves nothing. `never` leaves content out of "
            "every backup,",
            "so use it only for what you can get back or make again.",
        ]
        unseen = preview.plan.checkouts_not_looked_at
        if unseen:
            lines.append(
                f"Rules also apply to {_count(unseen, 'Checkout')} not looked at here, "
                "which may hold unsaved content."
            )
    return lines


def _large_item(item: LargeItem) -> list[str]:
    name = f"{display_path(item.path)}{_in_checkouts(len(item.contents))}"
    size = f"{format_size(item.size)} (~{format_size(item.compressed_size)})"
    layers = ", ".join(
        f"{layer} {format_size(size)}" for layer, size in item.sizes_by_layer().items()
    )
    files = _count(len(item.all_contents), "file")
    lines = [f"  {name}: {size} in {files}. {layers}"]
    large = item.large_files
    if large:
        count = _count(len(large), "file")
        _, largest = large[0]
        path, size = display_path(largest.path), format_size(largest.size)
        lines.append(f"    holds {count} over 100 MB, the largest {path} ({size})")
    for suggestion in item.suggestions:
        lines += [f"    {suggestion.rule}", f"      {_savings(suggestion)}"]
        if suggestion.code == LEAVE_OUT and _is_also_in_main(item):
            lines.append("      also leaves out the copy in the main checkout")
    reasons = {withheld.reason for withheld in item.withheld}
    if not item.suggestions and len(reasons) == 1 < len(item.withheld):
        lines.append(f"    No Rule is suggested, because {reasons.pop()}")
    else:
        for withheld in item.withheld:
            layer = NEVER if withheld.code == LEAVE_OUT else EXTRAS.name
            lines.append(f"    `{layer}` isn't suggested, because {withheld.reason}")
    return lines


def _is_also_in_main(item: LargeItem) -> bool:
    """Whether the main checkout has the item, and a linked worktree does too."""
    return len(item.contents) > 1 and any(
        checkout.scan.worktree is None for checkout, _ in item.contents
    )


def _savings(suggestion: Suggestion) -> str:
    """What a suggestion saves, where Cut-offs next to each other share an amount."""
    amounts: list[tuple[Saving, Saving]] = []  # The first and last with an amount.
    for saving in suggestion.savings:
        if amounts and amounts[-1][0].size == saving.size:
            amounts[-1] = (amounts[-1][0], saving)
        else:
            amounts.append((saving, saving))
    parts: list[str] = []
    for first, last in amounts:
        if first == last:
            where = f"at {first.cut_off}"
        elif last == suggestion.savings[-1]:
            where = f"from {first.cut_off} on"
        else:
            where = f"from {first.cut_off} to {last.cut_off}"
        size = format_size(abs(first.size))
        text = f"{size} (~{format_size(abs(first.archive_size))}) {where}"
        if first.size > 0:
            parts.append(text)
        elif first.size < 0:
            parts.append(f"adds {text}, because it brings back Ignored files")
    return f"saves {', '.join(parts)}"


def _databases(databases: Databases, top: int) -> list[str]:
    """SQLite files, grouped by the Cut-offs that leave them out."""
    groups: dict[str | None, list[Database]] = {}
    for database in databases.found:
        groups.setdefault(database.layer, []).append(database)
    if not groups:
        return []
    lines = ["", "SQLite databases that a Cut-off leaves out:"]
    for layer, group in groups.items():
        if layer is None:
            lines.append("  Left out by every Cut-off, because they are Ignored:")
        else:
            *names, last = (cut_off.name for cut_off in group[0].left_out_by)
            cut_offs = f"{', '.join(names)} and {last}" if names else last
            lines.append(f"  Left out by {cut_offs}:")
        for database in group[:top]:
            path = display_path(database.path) + _in_checkouts(len(database.sizes))
            lines.append(f"    {path}: {format_size(database.size)}")
        more = group[top:]
        if more:
            size = format_size(sum(database.size for database in more))
            lines.append(f"    and {len(more):,} more, {size} in all")
    # Directories with a built-in ignore, such as `node_modules`, go without saying.
    paths = {
        ignored.path: None
        for _, ignored in databases.partly_searched
        if ignored.assignment.rule_line is not None
    }
    for path in paths:
        lines.append(
            f"  Only the first {SEARCH_LIMIT:,} entries of {display_path(path)} were "
            "searched"
        )
    return lines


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
