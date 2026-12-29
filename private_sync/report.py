"""Render a plan as text for people."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from private_sync.backup_record import NOT_INCLUDED, Backup
from private_sync.checkout import CheckoutScan, IgnoredPath, Notice, ScannedFile
from private_sync.databases import SEARCH_LIMIT, Databases
from private_sync.equal_problems import (
    Problem,
    describe_problems,
    problem_of_project,
)
from private_sync.explain import Explanation
from private_sync.history import HistoryForm
from private_sync.large_items import LEAVE_OUT, LargeItem, Saving, Suggestion
from private_sync.layers import (
    EVERYTHING_ELSE,
    EXTRAS,
    HISTORY,
    LAYERS,
    NEVER,
    Assignment,
    GitState,
    layers_from,
)
from private_sync.old_archives import OldArchives
from private_sync.only_here import OnlyHere
from private_sync.outside_links import LinkedPlace
from private_sync.paths import display_path, printable
from private_sync.plan import NestedPlan, Plan
from private_sync.preview import Preview
from private_sync.project import Project
from private_sync.quantities import count, format_date, format_size
from private_sync.user_directories import config_file

_MAX_DATABASES = 10
_MAX_IGNORED = 10
_MAX_LINKED_PLACES = 10
# For each place that they lead to.
_MAX_LINKS = 3


def render_preview(preview: Preview) -> str:
    plan = preview.plan
    project = plan.project
    lines = [_project_line(project), *_project_facts(preview)]
    lines += ["", *_layer_table(preview), "", *_table_explanation(plan)]
    lines += _unpushed_branches(preview)
    lines += _warnings(preview)
    lines += _large_content(preview)
    lines += _largest_content(preview)
    lines += _worktrees_with_extras(preview)
    lines += _nested(plan, preview.top)
    lines += _databases(preview.databases, preview.top)
    lines += _outside_links(preview.outside_links, preview.top)
    lines += _ignored([path for scan in plan.checkouts for path in scan.ignored])
    lines += _notices("Notes", project, project.notes, plan.checkout_notes)
    lines += _notices(
        "Problems, which leave a backup incomplete",
        plan.project,
        plan.problems,
        plan.checkout_problems,
        is_copied=plan.git_error is not None,
    )
    return "\n".join(lines) + "\n"


def render_short_preview(preview: Preview) -> str:
    """The preview of one of several Projects, without what can wait for its own."""
    plan = preview.plan
    lines = [_project_line(plan.project), *_project_facts(preview)]
    lines += _layer_table(preview)
    large, more = preview.large_items, len(preview.more_large_items)
    if large:
        lines += ["Large content:", *map(_large_item_line, large)]
        if more:
            lines.append(f"  and {more:,} more")
    others = [
        (len(preview.rule_warnings) + preview.has_very_large_history, "warning"),
        (len(preview.databases.found), "SQLite database"),
        (len(plan.project.notes) + len(plan.checkout_notes), "note"),
    ]
    counts = [count(number, noun) for number, noun in others if number]
    links = sum(len(place.links) for place in preview.outside_links)
    if links:
        verb = "leads" if links == 1 else "lead"
        counts.append(f"{count(links, 'symlink')} that {verb} outside")
    with_extras = preview.worktrees_with_extras
    linked = len(with_extras.worktrees) + with_extras.more
    if linked:
        counts.append(
            f"{count(linked, 'linked worktree')} with content in {EXTRAS.name}"
        )
    if counts:
        lines.append(f"Not shown here: {', '.join(counts)}")
    lines += _notices(
        "Problems, which leave a backup incomplete",
        plan.project,
        plan.problems,
        plan.checkout_problems,
        is_copied=plan.git_error is not None,
    )[1:]
    return "\n".join(lines) + "\n"


def _project_line(project: Project) -> str:
    if project.is_bare:
        kind = "bare git repository"
    else:
        kind = "git repository" if project.is_repository else "plain directory"
    return f"Project: {display_path(str(project.root))} ({kind})"


def _project_facts(preview: Preview) -> list[str]:
    plan = preview.plan
    lines = []
    if plan.project.is_repository:
        only_here = preview.only_here
        lines = [
            _checkouts_line(plan),
            f"Commits on no remote: {_number(plan.unpushed_commits)}"
            f"{_what_is_missing(only_here)}",
        ]
        if only_here is not None:
            lines += _stashes_and_reflogs(only_here, plan.history_form)
    if plan.nested:
        commits = sum(nested.unpushed_commits or 0 for nested in plan.nested)
        lines.append(
            f"Nested repositories: {len(plan.nested):,}, with "
            f"{count(commits, 'commit')} on no remote"
        )
    return lines


def _number(number: int | None) -> str:
    return "unknown" if number is None else f"{number:,}"


def _what_is_missing(only_here: OnlyHere | None) -> str:
    if only_here is None or (only_here.has_remote and only_here.has_commits):
        return ""
    if only_here.has_commits:
        return " (the repository has no remote)"
    remote = "" if only_here.has_remote else " and no remote"
    return f" (the repository has no commits{remote})"


def _stashes_and_reflogs(only_here: OnlyHere, form: HistoryForm | None) -> list[str]:
    lines = []
    if only_here.stashes != 0:
        lines.append(f"Stashes: {_number(only_here.stashes)}")
    if only_here.only_in_reflogs != 0:
        number = _number(only_here.only_in_reflogs)
        saved = "which aren't saved"
        if form is HistoryForm.OBJECT_FILES:
            saved = "saved only among git's object files"
        lines.append(f"Commits that only a reflog has, {saved}: {number}")
    return lines


def _checkouts_line(plan: Plan) -> str:
    linked = sum(scan.worktree is not None for scan in plan.checkouts)
    left_out = len(plan.project.worktrees) - linked
    parts = ["main checkout"] if plan.project.main else []
    if linked or not (parts or left_out):
        parts.append(count(linked, "linked worktree"))
    checkouts = " and ".join(parts) or "none"
    if left_out:
        checkouts += f" ({count(left_out, 'linked worktree')} left out)"
    return f"Checkouts: {checkouts}"


def _layer_table(preview: Preview) -> list[str]:
    plan = preview.plan
    archive_sizes = preview.archive_sizes()
    rows = [("Layer", "Files", "Size", "Total so far", "As Archive")]
    estimated = False
    for total in plan.layer_totals():
        files, size = str(total.files), format_size(total.size)
        if total.layer == HISTORY:
            estimated = plan.history_size is not None or bool(plan.nested)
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
    files = count(plan.unchanged_files, "tracked and unchanged file")
    lines += [
        "The size of history is what git's objects take on disk.",
        f"history also covers {files}.",
    ]
    objects = plan.lfs_objects()
    if objects:
        number = count(len(objects), "Git LFS object")
        lines.append(f"history includes {number} ({format_size(plan.lfs_size())}).")
        if plan.lfs_size(EXTRAS) != plan.lfs_size():
            lines.append(
                "A later Cut-off that has one of them as a file doesn't count it twice."
            )
    return lines


def _unpushed_branches(preview: Preview) -> list[str]:
    found, top = preview.only_here, preview.top
    if found is None:
        return []
    title = "Branches with commits on no remote"
    if found.branches is None:
        return ["", f"{title}: unknown"]
    lines = [
        f"  {display_path(branch.name)}: {format_date(branch.time)}"
        for branch in found.branches[:top]
    ]
    more = len(found.branches) - top
    if more > 0:
        lines.append(f"  and {more:,} more")
    if found.on_no_branch:
        commits = count(found.on_no_branch, "commit")
        lines.append(f"  on no branch, but on a tag or a detached HEAD: {commits}")
    return ["", f"{title}, by the date of their latest:", *lines] if lines else []


def _warnings(preview: Preview) -> list[str]:
    lines: list[str] = []
    if preview.has_very_large_history:
        size = format_size(preview.history_size)
        lines.append(
            f"  history is very large (~{size}). Only the Cut-off unsaved leaves it out"
        )
        saving = preview.history_saving
        if saving is not None:
            lines += [
                "  To save only the commits on no remote "
                f"(~{format_size(saving.size)}), add these lines",
                f"  to {display_path(str(config_file()))}. A restore then needs the "
                "remote:",
                *(f"    {line}" for line in saving.lines.splitlines()),
            ]
    for warning in preview.rule_warnings:
        rule = display_path(str(warning.rule))
        lines.append(f"  line {warning.rule.line}: {rule} {warning.message}")
    return ["", "Warnings:", *lines] if lines else []


def _nested(plan: Plan, top: int) -> list[str]:
    """What is saved of nested repositories, those with the most to lose first."""
    left_out = _nested_left_out(plan)
    if not (plan.nested or left_out):
        return []
    rows: dict[tuple[str, str], list[NestedPlan]] = {}
    for nested in plan.nested:
        rows.setdefault((nested.path, _nested_history(nested)), []).append(nested)
    ordered = sorted(
        rows.items(),
        key=lambda row: (
            row[1][0].urgency,
            -sum(nested.history_size or 0 for nested in row[1]),
            row[0],
        ),
    )
    lines = ["", "Nested repositories, whose files are counted above:"]
    for (path, history), found in ordered[:top]:
        where = display_path(path) + _in_checkouts(len(found))
        worktree = found[0].outer.worktree
        if len(found) == 1 and worktree is not None:
            where = f"worktree {display_path(worktree)}, {where}"
        lines.append(f"  {where}: {history}")
    if len(ordered) > top:
        pushed = sum(not found[0].may_be_only_here for _, found in ordered[top:])
        lines.append(
            f"  and {len(ordered) - top:,} more, {pushed:,} of them with all commits "
            "on a remote"
        )
    lines += left_out
    if any(nested.leaves_out_pushed for nested in plan.nested):
        lines += [
            "Their commits and unchanged files that are on a remote aren't saved. A "
            "restore gets",
            "them from there.",
        ]
    return lines


def _nested_history(nested: NestedPlan) -> str:
    """What a backup saves of the history of a nested repository."""
    size = f" (~{format_size(nested.history_size or 0)})"
    if nested.git_error is not None:
        return f"git can't use it, so all of its git directory{size}"
    record = nested.record
    if record is not None and not record.has_commits:
        but = f", but stashes or staged content{size}" if nested.history_size else ""
        return f"no commits{but}"
    if not nested.leaves_out_pushed:
        if record is not None and record.remotes:
            why = "git doesn't know what its remote has"
        else:
            why = "no remote"
        return f"{why}, so all of its history{size}"
    if nested.unpushed_commits:
        return f"{count(nested.unpushed_commits, 'commit')} on no remote{size}"
    if nested.history_size:
        return f"stashes or staged content on no remote{size}"
    return "all commits are on a remote"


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
                f"Rules also apply to {count(unseen, 'Checkout')} not looked at here, "
                "which may hold unsaved content."
            )
    return lines


def _worktrees_with_extras(preview: Preview) -> list[str]:
    found = preview.worktrees_with_extras
    if not (found.worktrees or found.more):
        return []
    lines = [
        "",
        f"Linked worktrees with content in {EXTRAS.name}, which any smaller Cut-off "
        "leaves out:",
    ]
    shown: set[str] = set()
    for worktree in found.worktrees:
        item = worktree.item
        path = display_path(item.path)
        name = display_path(worktree.scan.worktree or "")
        files, largest = count(worktree.files, "file"), worktree.largest_size
        lines.append(
            f"  {name}: {format_size(worktree.size)} in {files}, of which {path} has "
            f"{format_size(largest)}"
        )
        if item.path in shown:
            lines.append(f"    see above for {path}")
            continue
        shown.add(item.path)
        for suggestion in item.suggestions:
            lines += [f"    {suggestion.rule}", f"      {_additions(item, suggestion)}"]
        for withheld in item.withheld:
            lines.append(f"    No Rule is suggested, because {withheld.reason}")
    if found.more:
        size = format_size(found.more_size)
        lines.append(f"  and {count(found.more, 'more worktree')}, {size} in all")
    if any(worktree.item.suggestions for worktree in found.worktrees):
        lines += [
            f"With such a line, a backup up to {EVERYTHING_ELSE.name} has that "
            "content. The line applies",
            "to every Checkout, and to files that are added later, whatever they are.",
        ]
        unseen = preview.plan.checkouts_not_looked_at
        if unseen:
            lines.append(
                f"The lines also apply to {count(unseen, 'Checkout')} not looked at "
                "here, which may hold unsaved content."
            )
    return lines


def _additions(item: LargeItem, suggestion: Suggestion) -> str:
    """What moving content to `everything-else` adds to the last two Cut-offs."""

    def amount(saving: Saving) -> str:
        return f"{format_size(-saving.size)} (~{format_size(-saving.archive_size)})"

    *_, before_last, last = suggestion.savings
    if not before_last.size:
        return (
            f"adds nothing at {before_last.cut_off}, because the history has the same "
            "content of Git LFS"
        )
    text = f"adds {amount(before_last)} at {before_last.cut_off}"
    checkouts = sum(
        any(content.layer == EXTRAS.name for content in contents)
        for _, contents in item.contents
    )
    if checkouts > 1:
        text += f", from {checkouts:,} Checkouts"
    if last.size:
        text += (
            f", and {amount(last)} at {last.cut_off} for Ignored files that it brings "
            "back"
        )
    return text


def _largest_content(preview: Preview) -> list[str]:
    if not preview.largest:
        return []
    lines = ["", "Largest content of each Layer, whatever its size:"]
    for of_layer in preview.largest:
        lines.append(f"  {of_layer.layer}:")
        for item in of_layer.items:
            name = f"{display_path(item.path)}{_in_checkouts(len(item.checkouts))}"
            files = f" in {count(item.files, 'file')}" if item.files > 1 else ""
            lines.append(f"    {name}: {format_size(item.size)}{files}")
        if of_layer.more:
            size = format_size(of_layer.more_size)
            one = of_layer.more == 1
            which = "file or directory" if one else "files or directories"
            lines.append(f"    and {of_layer.more:,} more {which}, {size} in all")
    return lines


def _large_item_line(item: LargeItem) -> str:
    name = f"{display_path(item.path)}{_in_checkouts(len(item.contents))}"
    size = f"{format_size(item.size)} (~{format_size(item.compressed_size)})"
    layers = ", ".join(
        f"{layer} {format_size(size)}" for layer, size in item.sizes_by_layer().items()
    )
    files = count(len(item.all_contents), "file")
    return f"  {name}: {size} in {files}. {layers}"


def _large_item(item: LargeItem) -> list[str]:
    lines = [_large_item_line(item)]
    large = item.large_files
    if large:
        files = count(len(large), "file")
        _, largest = large[0]
        path, size = display_path(largest.path), format_size(largest.size)
        lines.append(f"    holds {files} over 100 MB, the largest {path} ({size})")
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
    groups = databases.by_layer()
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
    return lines + _partly_searched(databases)


def _databases_left_out(databases: Databases) -> list[str]:
    """SQLite files that one Archive doesn't have."""
    if not databases.found:
        return []
    lines = ["", "SQLite databases that aren't in the Archive:"]
    for database in databases.found[:_MAX_DATABASES]:
        path = display_path(database.path) + _in_checkouts(len(database.sizes))
        place = "Ignored" if database.layer is None else f"in {database.layer}"
        lines.append(f"  {path}: {format_size(database.size)}, {place}")
    more = databases.found[_MAX_DATABASES:]
    if more:
        size = format_size(sum(database.size for database in more))
        lines.append(f"  and {len(more):,} more, {size} in all")
    return lines + _partly_searched(databases)


def _partly_searched(databases: Databases) -> list[str]:
    # Directories with a built-in ignore, such as `node_modules`, go without saying.
    paths = {
        ignored.path: None
        for _, ignored in databases.partly_searched
        if ignored.assignment.rule_line is not None
    }
    return [
        f"  Only the first {SEARCH_LIMIT:,} entries of {display_path(path)} were "
        "searched"
        for path in paths
    ]


def _outside_links(
    places: list[LinkedPlace], limit: int, all_listed_in: str | None = None
) -> list[str]:
    """The symlinks that lead outside, by the place they lead to."""
    if not places:
        return []
    lines = ["", "Symlinks that lead outside the Project, where nothing is saved:"]
    for place in places[:limit]:
        links = list(place.checkouts_by_path().items())
        names = ", ".join(_link(path, scans) for path, scans in links[:_MAX_LINKS])
        more = len(links) - _MAX_LINKS
        names += f" and {more:,} more" if more > 0 else ""
        lines.append(f"  {display_path(place.path)}: {names}")
    more = places[limit:]
    if more:
        links = count(sum(len(place.links) for place in more), "symlink")
        where = f", all listed in {all_listed_in}" if all_listed_in else ""
        lines.append(f"  and {count(len(more), 'more place')}, with {links}{where}")
    return lines


def _link(path: str, scans: list[CheckoutScan]) -> str:
    name, worktree = display_path(path), scans[0].worktree
    if len(scans) == 1 and worktree is not None:
        return f"{name} in worktree {display_path(worktree)}"
    return name + _in_checkouts(len(scans))


def _ignored(ignored: list[IgnoredPath]) -> list[str]:
    if not ignored:
        return []
    lines = ["", _ignored_by_rule(ignored)]
    # The same path tends to be Ignored in every Checkout. The most common come first.
    paths = sorted(
        Counter(ignored_path(path) for path in ignored).items(),
        key=lambda item: (-item[1], item[0]),
    )
    for path, checkouts in paths[:_MAX_IGNORED]:
        lines.append(f"  {path}{_in_checkouts(checkouts)}")
    if len(paths) > _MAX_IGNORED:
        lines.append(f"  and {len(paths) - _MAX_IGNORED:,} more")
    return lines


def ignored_path(ignored: IgnoredPath) -> str:
    but = " (apart from files that the history has)" if ignored.has_history else ""
    return f"{display_path(ignored.path)}{but}"


def _ignored_by_rule(ignored: list[IgnoredPath]) -> str:
    rules = Counter(_rule_text(path.assignment) for path in ignored)
    by_rule = ", ".join(f"{rule} ({count:,})" for rule, count in sorted(rules.items()))
    return f"Ignored, and in no Layer: {by_rule}"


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
    project: Project,
    of_project: Iterable[Notice],
    of_checkouts: Iterable[tuple[CheckoutScan, Notice]] = (),
    all_listed_in: str = "",
    *,
    is_copied: bool = False,
) -> list[str]:
    """A section of notices, where those that differ only in their place are shown once.

    The same one in several Checkouts counts as one place. What affects the most
    Checkouts comes first.

    `all_listed_in` is where to look for those that are cut off. `is_copied` says
    that the git directory of the Project is copied.
    """
    places: dict[Notice, list[CheckoutScan]] = {}
    for scan, notice in of_checkouts:
        places.setdefault(notice, []).append(scan)
    problems = [
        problem_of_project(it.code, it.message, project.root, is_copied=is_copied)
        for it in of_project
    ]
    problems += [
        Problem(
            notice.message,
            _place(notice, scans),
            path=str(scans[0].root / notice.path),
            code=notice.code,
            number=len(scans),
        )
        for notice, scans in sorted(places.items(), key=lambda item: -len(item[1]))
    ]
    items = describe_problems(problems, all_listed_in=all_listed_in)
    lines = ["  " + item.replace("\n", "\n    ") for item in items]
    return ["", f"{title}:", *lines] if lines else []


def _place(notice: Notice, scans: list[CheckoutScan]) -> str:
    path = display_path(notice.path) if notice.path else ""
    if len(scans) > 1:
        return (path or "all files") + _in_checkouts(len(scans))
    worktree = scans[0].worktree
    if worktree is None:
        return path
    name = f"worktree {display_path(worktree)}"
    return f"{name}, {path}" if path else name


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
    lines += _notices("Notes", explanation.project, explanation.notes)
    lines += _notices(
        "Problems, which leave a backup incomplete",
        explanation.project,
        explanation.problems,
    )
    return "\n".join(lines) + "\n"


def render_backup(backup: Backup) -> str:
    plan, project = backup.plan, backup.plan.project
    lines = [
        _project_line(project),
        *([_checkouts_line(plan)] if project.is_repository else []),
        f"Archive: {display_path(str(backup.path))}",
        f"Size: {format_size(backup.size)} ({format_size(backup.content_size)} before "
        "compression)",
        *_free_space(backup),
        f"Layers: {', '.join(layer.name for layer in backup.layers)}",
    ]
    totals = {total.layer: total for total in plan.layer_totals()}
    for layer in backup.layers_left_out:
        total = totals[layer]
        files = "" if layer == HISTORY else f"{count(total.files, 'file')}, "
        lines.append(f"Left out: {layer.name} ({files}{format_size(total.size)})")
    lines += _saved_nested(backup)
    ignored = [path for scan in plan.checkouts for path in scan.ignored]
    if ignored:
        lines.append(_ignored_by_rule(ignored))
    lines += _databases_left_out(backup.databases)
    document = f"{NOT_INCLUDED} in the Archive"
    lines += _outside_links(backup.outside_links, _MAX_LINKED_PLACES, document)
    # Problems come last, where they are seen first.
    lines += _notices("Notes", project, project.notes, backup.notes, document)
    lines += _notices(
        "Problems, which leave the Archive incomplete",
        plan.project,
        plan.problems,
        backup.problems,
        document,
        is_copied=backup.git_copy is not None,
    )
    lines += old_archives_lines(backup.old_archives)
    return "\n".join(lines) + "\n"


def _free_space(backup: Backup) -> list[str]:
    if backup.free_space is None:
        return []
    return [f"Free on the Target: {format_size(backup.free_space)}"]


def _saved_nested(backup: Backup) -> list[str]:
    lines = []
    if backup.nested:
        lines.append(f"Nested repositories: {len(backup.nested):,}")
    from_remote = sum(
        nested.git is not None and nested.git.leaves_out_pushed
        for nested in backup.nested
    )
    if from_remote:
        start = "A restore"
        if len(backup.nested) > 1:
            start = f"For {from_remote:,} of them, a restore"
        remote = "its remote" if from_remote == 1 else "their remotes"
        what = "it" if from_remote == 1 else "them"
        lines += [
            f"  {start} also needs {remote}, or another clone, for the older",
            f"  commits and the unchanged files. {NOT_INCLUDED} in the Archive lists "
            f"{what}.",
        ]
    return lines + _nested_left_out(backup.plan)


def _nested_left_out(plan: Plan) -> list[str]:
    left_out = sum(len(scan.left_out) for scan in plan.checkouts)
    what = "repository" if left_out == 1 else "repositories"
    return [f"  {left_out:,} nested {what} left out by a Rule"] if left_out else []


def old_archives_lines(old: OldArchives | None) -> list[str]:
    """What `keep` did. Every deleted Archive is listed, however many there are."""
    if old is None:
        return []
    lines = []
    if old.deleted:
        lines += [
            "",
            f"Deleted older Archives. The Target keeps {old.keep:,} of this kind:",
            *(f"  {display_path(name)}" for name in old.deleted),
        ]
    if old.failed:
        lines += [
            "",
            "Older Archives that couldn't be deleted. The next run tries again:",
            *(f"  {display_path(name)}: {reason}" for name, reason in old.failed),
        ]
    if old.waiting:
        lines += [
            "",
            f"Stopped before deleting {count(old.waiting, 'older Archive')}. The next "
            "run does that.",
        ]
    if old.not_older:
        lines += [
            "",
            f"Kept {count(old.not_older, 'other Archive')} of this kind without an "
            "earlier date than the new one.",
            "Unless another run made them just now, check this computer's clock.",
        ]
    if old.error is not None:
        lines += ["", f"No older Archives were deleted: {printable(old.error)}"]
    return lines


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
