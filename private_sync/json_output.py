"""Write the result of `preview` or `explain` as one JSON document.

The schema is `schemas/private-sync-output.schema.json`, which also describes every
stable code. Lists are in a fixed order, so the same result gives the same bytes.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

from private_sync import __version__
from private_sync.checkout import CheckoutScan, IgnoredPath, Notice, ScannedFile
from private_sync.databases import SQLITE_LEFT_OUT, Databases
from private_sync.encryption import without_keys
from private_sync.explain import Explanation
from private_sync.file_facts import (
    Amount,
    by_assignment,
    by_extension,
    by_gitignore_rule,
)
from private_sync.git_status import (
    GitError,
    GitignoreRule,
    gitignore_rules,
    hide_credentials,
    remote_urls,
)
from private_sync.large_items import (
    LargeItem,
    LargestOfLayer,
    Suggestion,
    Withheld,
    WorktreesWithExtras,
)
from private_sync.layers import (
    ASSIGNMENT_RULES_VERSION,
    HISTORY,
    LAYERS,
    NEVER,
    Assignment,
    Layer,
    Rule,
    layers_from,
)
from private_sync.only_here import OnlyHere
from private_sync.outside_links import LinkedPlace
from private_sync.paths import portable_path
from private_sync.plan import Plan
from private_sync.preview import VERY_LARGE_HISTORY, Preview
from private_sync.project import Project
from private_sync.rules import RULES_FILE_NAME, exact_pattern
from private_sync.saved_state import checkout_directory
from private_sync.several_projects import FoundProjects
from private_sync.user_directories import config_file

_Entry = TypeVar("_Entry")

# Raise the first number for a change that readers of older documents can't handle.
SCHEMA_VERSION = "1.0"

_MAX_EXTENSIONS = 5
# For `explain`, which has no option for it.
_MAX_LISTED = 20


def error_document(code: str, message: str) -> str:
    return _document("error", _error(code, message))


def preview_document(preview: Preview) -> str:
    return _document("preview", _preview(preview))


def previews_document(
    found: FoundProjects, entries: Sequence[dict], *, has_problems: bool, top: int
) -> str:
    """`entries` are from `preview_entry` and `error_entry`, one for each Project."""
    previews = [entry["preview"] for entry in entries if entry["preview"]]
    content = {
        "directory": portable_path(str(found.directory)),
        "projects": list(entries),
        "total": {
            "projects": len(entries),
            "failed": len(entries) - len(previews),
            "cut_offs": [
                {
                    "cut_off": layer.name,
                    "size": sum(total["size"] for total in totals),
                    "size_is_estimate": any(it["size_is_estimate"] for it in totals),
                    "estimated_archive_size": sum(
                        total["estimated_archive_size"] for total in totals
                    ),
                }
                for layer, totals in (
                    (layer, [preview["cut_offs"][place] for preview in previews])
                    for place, layer in enumerate(LAYERS)
                )
            ],
        },
        "has_problems": has_problems,
        "notes": _notices(found.notes, [], top=top),
    }
    return _document("previews", content)


def preview_entry(preview: Preview) -> dict:
    """One Project in the document for several."""
    path = portable_path(str(preview.plan.project.root))
    return {"path": path, "preview": _preview(preview), "error": None}


def error_entry(path: Path, code: str, message: str) -> dict:
    """A Project without a preview in the document for several."""
    return {
        "path": portable_path(str(path)),
        "preview": None,
        "error": _error(code, message),
    }


def explanation_document(explanation: Explanation) -> str:
    return _document("explanation", _explanation(explanation))


def _error(code: str, message: str) -> dict:
    return {"code": code, "message": _message(without_keys(message))}


def _document(kind: str, content: dict) -> str:
    document = {
        "schema_version": SCHEMA_VERSION,
        "private_sync_version": __version__,
        "assignment_rules_version": ASSIGNMENT_RULES_VERSION,
        "document": kind,
        kind: content,
    }
    # ASCII can be printed whatever the encoding of the output is.
    return json.dumps(document, indent=1, ensure_ascii=True) + "\n"


def _message(text: str) -> str:
    """Text for people, without credentials. A byte that isn't UTF-8 is escaped."""
    return hide_credentials(text).encode("utf-8", "backslashreplace").decode()


def _cut(
    found: Sequence[_Entry],
    limit: int,
    describe: Callable[[_Entry], object],
    size: Callable[[_Entry], int] | None = None,
) -> dict:
    """The start of a list, with how much was cut. Without `size`, that isn't known."""
    return {
        "items": [describe(entry) for entry in found[:limit]],
        "omitted": _omitted(found[limit:], size),
    }


def _omitted(entries: Sequence[_Entry], size: Callable[[_Entry], int] | None) -> dict:
    return {
        "count": len(entries),
        "size": None if size is None else sum(map(size, entries)),
    }


# The parts that several documents use.


def _project(project: Project) -> dict:
    return {"path": portable_path(str(project.root)), "kind": project.kind}


def _checkout_name(worktree: str | None) -> str:
    return portable_path(checkout_directory(worktree))


def _checkout_names(worktrees: Iterable[str | None], limit: int) -> dict:
    return _cut(list(worktrees), limit, _checkout_name)


def _rule(line: int | None, layer: str | None, pattern: str) -> dict:
    return {
        "source": "built-in" if line is None else "project",
        "line": line,
        "destination": layer or NEVER,
        "pattern": portable_path(pattern),
    }


def _project_rule(rule: Rule | None) -> dict | None:
    return None if rule is None else _rule(rule.line, rule.layer, rule.pattern)


def _deciding_rule(assignment: Assignment) -> dict | None:
    if assignment.rule is None:
        return None
    return _rule(assignment.rule_line, assignment.layer, assignment.rule)


def _gitignore_rule(rule: GitignoreRule | None) -> dict | None:
    if rule is None:
        return None
    return {
        "source": portable_path(rule.source),
        "line": rule.line,
        "pattern": portable_path(rule.pattern),
    }


def _amount(amount: Amount) -> dict:
    return {"files": amount.files, "size": amount.size}


def _newest_time(files: Iterable[ScannedFile]) -> str | None:
    newest = max((file.modified_ns for file in files), default=None)
    return None if newest is None else _time(newest // 10**9)


def _time(seconds: int) -> str | None:
    try:
        time = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    except OverflowError:
        return None
    return time.isoformat().replace("+00:00", "Z")


def _content(files: Sequence[ScannedFile]) -> dict:
    return {
        "files": len(files),
        "size": sum(file.facts.size for file in files),
        "newest_modification_time": _newest_time(files),
        "extensions": _cut(
            by_extension(files),
            _MAX_EXTENSIONS,
            lambda entry: {"extension": portable_path(entry[0]), **_amount(entry[1])},
            lambda entry: entry[1].size,
        ),
        "assignments": [
            {
                "layer": assignment.layer,
                "reason": assignment.reason,
                "rule": _deciding_rule(assignment),
                "git_state": git_state.name.lower().replace("_", "-"),
                **_amount(amount),
            }
            for assignment, git_state, amount in by_assignment(files)
        ],
    }


def _notices(
    of_project: Iterable[Notice],
    of_checkouts: Iterable[tuple[CheckoutScan, Notice]],
    *,
    top: int,
) -> dict:
    """At most `top` notices, where the same one in several Checkouts is one entry."""
    places: dict[Notice, list[str | None]] = {}
    for scan, notice in of_checkouts:
        places.setdefault(notice, []).append(scan.worktree)
    found = [*((notice, None) for notice in of_project), *places.items()]

    def describe(entry: tuple[Notice, list[str | None] | None]) -> dict:
        notice, worktrees = entry
        return {
            "code": notice.code,
            "path": portable_path(notice.path) if notice.path else None,
            "message": _message(notice.message),
            "checkouts": worktrees and _checkout_names(worktrees, top),
        }

    return _cut(found, top, describe)


def _ignored_path(ignored: IgnoredPath, checkouts: dict | None) -> dict:
    return {
        "path": portable_path(ignored.path),
        "rule": _deciding_rule(ignored.assignment),
        "has_history": ignored.has_history,
        "checkouts": checkouts,
    }


# What `preview` shows.


def _preview(preview: Preview) -> dict:
    plan, top = preview.plan, preview.top
    project = plan.project
    return {
        "project": _project(project),
        "checkouts": _checkouts(preview),
        "remotes": _remotes(project),
        "commits_on_no_remote": plan.unpushed_commits,
        "only_here": _only_here(preview.only_here, top),
        "history_form": plan.history_form,
        "git_lfs": _git_lfs(plan),
        "unchanged_tracked_files": plan.unchanged_files,
        "nested_repositories": _nested_repositories(plan, top),
        "rules": _rules(plan),
        **_totals(preview),
        "has_problems": plan.has_problems,
        "problems": _notices(plan.problems, plan.checkout_problems, top=top),
        "notes": _notices(project.notes, plan.checkout_notes, top=top),
        "warnings": _warnings(preview),
        "top": top,
        "large_items": _large_items(preview),
        "largest_by_layer": [_largest(it, top) for it in preview.largest],
        "worktrees_with_extras": _worktrees_with_extras(preview.worktrees_with_extras),
        "databases": _databases(preview.databases, top),
        "databases_partly_searched": _partly_searched(preview.databases, top),
        "outside_links": _outside_links(preview.outside_links, top),
        "ignored": _ignored(plan, top),
    }


def _only_here(found: OnlyHere | None, top: int) -> dict | None:
    if found is None:
        return None
    return {
        "has_commits": found.has_commits,
        "branches": (
            None
            if found.branches is None
            else _cut(
                found.branches,
                top,
                lambda branch: {
                    "name": portable_path(branch.name),
                    "latest_commit_time": _time(branch.time),
                },
            )
        ),
        "commits_on_no_branch": found.on_no_branch,
        "stashes": found.stashes,
        "commits_only_in_reflogs": found.only_in_reflogs,
    }


def _git_lfs(plan: Plan) -> dict | None:
    if not plan.all_lfs:
        return None
    objects = plan.lfs_objects()
    return {"objects": len(objects), "size": sum(item.size for item in objects)}


def _checkouts(preview: Preview) -> list[dict]:
    project = preview.plan.project
    included = {checkout.scan.worktree: checkout for checkout in preview.contents}
    found = [
        *((item.worktree, item.path, "left-out") for item in project.checkouts),
        *((item.worktree, item.path, "missing") for item in project.missing),
    ]
    checkouts = []
    # The main checkout sorts first.
    for worktree, path, state in sorted(found, key=lambda item: item[0] or ""):
        content = included.get(worktree)
        files = size = None
        if content is not None:
            state = "included"
            files = len(content.contents)
            size = sum(file.size for file in content.contents)
        checkouts.append(
            {
                "checkout": _checkout_name(worktree),
                "path": None if path is None else portable_path(str(path)),
                "state": state,
                "files": files,
                "size": size,
            }
        )
    return checkouts


def _nested_repositories(plan: Plan, limit: int) -> dict:
    """At most `limit` of them, those with something that is on no remote first."""
    ordered = sorted(
        plan.nested,
        key=lambda nested: (
            nested.urgency,
            -(nested.history_size or 0),
            nested.outer.worktree or "",
            nested.path,
        ),
    )
    left_out = [(scan, path) for scan in plan.checkouts for path in scan.left_out]
    return {
        "count": len(plan.nested),
        "commits_on_no_remote": sum(it.unpushed_commits or 0 for it in plan.nested),
        **_cut(
            ordered,
            limit,
            lambda nested: {
                "checkout": _checkout_name(nested.outer.worktree),
                "path": portable_path(nested.path),
                "remotes": nested.record and _remote_list(nested.record.remotes),
                "commits_on_no_remote": nested.unpushed_commits,
                "history_form": nested.history_form,
                "history_size": nested.history_size,
                "is_all_on_a_remote": not nested.may_be_only_here,
            },
            lambda nested: nested.history_size or 0,
        ),
        "left_out_by_rule": _cut(
            left_out,
            limit,
            lambda entry: {
                "checkout": _checkout_name(entry[0].worktree),
                "path": portable_path(entry[1]),
            },
        ),
    }


def _remotes(project: Project) -> list[dict] | None:
    if project.git_directory is None:
        return None
    try:
        return _remote_list(remote_urls(project.git_directory))
    except GitError:
        return None


def _remote_list(urls: Mapping[str, str]) -> list[dict]:
    return [
        {"name": portable_path(name), "url": portable_path(url)}
        for name, url in sorted(urls.items())
    ]


def _rules(plan: Plan) -> dict:
    file = plan.project.root / RULES_FILE_NAME
    return {
        "file": portable_path(str(file)),
        "file_exists": os.path.lexists(file),
        "source": _message(plan.rules.source),
        "rules": [_project_rule(rule) for rule in plan.rules.rules],
    }


def _totals(preview: Preview) -> dict:
    archive_sizes = preview.archive_sizes()
    plan = preview.plan
    has_estimate = plan.history_size is not None or bool(plan.nested)
    layers, cut_offs = [], []
    is_estimate = False
    for total in preview.plan.layer_totals():
        is_history = total.layer == HISTORY
        is_estimate = is_estimate or (is_history and has_estimate)
        layers.append(
            {
                "layer": total.layer.name,
                "files": None if is_history else total.files,
                "size": total.size,
                "size_is_estimate": is_history and has_estimate,
            }
        )
        cut_offs.append(
            {
                "cut_off": total.layer.name,
                "size": total.size_through,
                "size_is_estimate": is_estimate,
                "estimated_archive_size": archive_sizes[total.layer.name],
            }
        )
    return {"layers": layers, "cut_offs": cut_offs}


def _warnings(preview: Preview) -> list[dict]:
    warnings = []
    if preview.has_very_large_history:
        message = "the history is very large. Only the Cut-off unsaved leaves it out"
        saving = preview.history_saving
        if saving is not None:
            message += (
                f". `config_lines`, in {config_file()}, would save only the commits on "
                "no remote. A restore then needs the remote"
            )
        warnings.append(
            {
                "code": VERY_LARGE_HISTORY,
                "message": _message(message),
                "rule": None,
                "size": preview.history_size,
                "config_lines": saving and saving.lines,
                "size_with_config_lines": saving and saving.size,
            }
        )
    for warning in preview.rule_warnings:
        warnings.append(
            {
                "code": warning.code,
                "message": _message(f"line {warning.rule.line} {warning.message}"),
                "rule": _project_rule(warning.rule),
                "size": None,
                "config_lines": None,
                "size_with_config_lines": None,
            }
        )
    return warnings


def _large_items(preview: Preview) -> dict:
    items = preview.large_items
    return {
        "items": [
            _large_item(item, preview, rules)
            for item, rules in zip(items, by_gitignore_rule(items), strict=True)
        ],
        "omitted": _omitted(preview.more_large_items, lambda item: item.size),
    }


def _largest(of_layer: LargestOfLayer, top: int) -> dict:
    return {
        "layer": of_layer.layer,
        "items": [
            {
                "path": portable_path(item.path),
                "files": item.files,
                "size": item.size,
                "checkouts": _checkout_names(item.checkouts, top),
            }
            for item in of_layer.items
        ],
        "omitted": {"count": of_layer.more, "size": of_layer.more_size},
    }


def _worktrees_with_extras(found: WorktreesWithExtras) -> dict:
    return {
        "items": [
            {
                "checkout": _checkout_name(worktree.scan.worktree),
                "files": worktree.files,
                "size": worktree.size,
                "largest": {
                    "path": portable_path(worktree.item.path),
                    "files": worktree.largest_files,
                    "size": worktree.largest_size,
                },
                "suggestions": [_suggestion(it) for it in worktree.item.suggestions],
                "withheld": [_withheld(it) for it in worktree.item.withheld],
            }
            for worktree in found.worktrees
        ],
        "omitted": {"count": found.more, "size": found.more_size},
    }


def _large_item(
    item: LargeItem,
    preview: Preview,
    rules: list[tuple[GitignoreRule, Amount]] | None,
) -> dict:
    top = preview.top
    in_checkouts = [
        (checkout.scan, [content.file for content in contents])
        for checkout, contents in item.contents
    ]
    in_checkouts.sort(key=lambda entry: -_size(entry[1]))
    with_content = {scan.worktree for scan, _ in in_checkouts}
    present, absent = [], []
    for scan in preview.plan.checkouts:
        if scan.worktree not in with_content:
            path = os.path.join(scan.root, item.path.removesuffix("/"))
            (present if os.path.lexists(path) else absent).append(scan.worktree)
    return {
        "code": item.code,
        "path": portable_path(item.path),
        "pattern": exact_pattern(item.path),
        "content": _content([content.file for content in item.all_contents]),
        "estimated_archive_size": item.compressed_size,
        "gitignore_rules": (
            rules
            if rules is None
            else _cut(
                rules,
                top,
                lambda entry: {"rule": _gitignore_rule(entry[0]), **_amount(entry[1])},
                lambda entry: entry[1].size,
            )
        ),
        "in_main_checkout": None in with_content,
        "checkouts": _cut(
            in_checkouts,
            top,
            lambda entry: {
                "checkout": _checkout_name(entry[0].worktree),
                "files": len(entry[1]),
                "size": _size(entry[1]),
                "newest_modification_time": _newest_time(entry[1]),
            },
            lambda entry: _size(entry[1]),
        ),
        "present_without_content": _checkout_names(present, top),
        "absent_from": _checkout_names(absent, top),
        "large_files": _cut(
            item.large_files,
            top,
            lambda entry: {
                "checkout": _checkout_name(entry[0].worktree),
                "path": portable_path(entry[1].path),
                "size": entry[1].size,
            },
            lambda entry: entry[1].size,
        ),
        "suggestions": [_suggestion(suggestion) for suggestion in item.suggestions],
        "withheld": [_withheld(withheld) for withheld in item.withheld],
    }


def _size(files: Iterable[ScannedFile]) -> int:
    return sum(file.facts.size for file in files)


def _suggestion(suggestion: Suggestion) -> dict:
    return {
        "code": suggestion.code,
        "line": suggestion.rule,
        "needs_confirmation": suggestion.needs_confirmation,
        "savings": [
            {
                "cut_off": saving.cut_off,
                "size": saving.size,
                "estimated_archive_size": saving.archive_size,
            }
            for saving in suggestion.savings
        ],
    }


def _withheld(withheld: Withheld) -> dict:
    return {
        "code": withheld.code,
        "reason_code": withheld.reason_code,
        "message": _message(withheld.reason),
    }


def _databases(databases: Databases, top: int) -> list[dict]:
    return [
        {
            "code": SQLITE_LEFT_OUT,
            "layer": layer,
            "left_out_by": _names(group[0].left_out_by),
            "databases": _cut(
                group,
                top,
                lambda database: {
                    "path": portable_path(database.path),
                    "size": database.size,
                    "checkouts": _checkout_names(
                        (scan.worktree for scan, _ in database.sizes), top
                    ),
                },
                lambda database: database.size,
            ),
        }
        for layer, group in databases.by_layer().items()
    ]


def _names(layers: Iterable[Layer]) -> list[str]:
    return [layer.name for layer in layers]


def _partly_searched(databases: Databases, top: int) -> dict:
    places: dict[str, list[str | None]] = {}
    for scan, ignored in databases.partly_searched:
        places.setdefault(ignored.path, []).append(scan.worktree)
    return _cut(
        list(places.items()),
        top,
        lambda entry: {
            "path": portable_path(entry[0]),
            "checkouts": _checkout_names(entry[1], top),
        },
    )


def _outside_links(places: list[LinkedPlace], top: int) -> dict:
    return _cut(
        places,
        top,
        lambda place: {
            "path": portable_path(place.path),
            "links": _cut(
                place.links,
                top,
                lambda link: {
                    "checkout": _checkout_name(link.scan.worktree),
                    "path": portable_path(link.path),
                    "leads_to": portable_path(link.leads_to),
                },
            ),
        },
    )


def _ignored(plan: Plan, top: int) -> dict:
    by_rule: Counter[Assignment] = Counter()
    places: dict[IgnoredPath, list[str | None]] = {}
    for scan in plan.checkouts:
        for ignored in scan.ignored:
            by_rule[ignored.assignment] += 1
            places.setdefault(ignored, []).append(scan.worktree)

    def rule_order(assignment: Assignment) -> tuple[int, str]:
        return assignment.rule_line or 0, assignment.rule or ""

    paths = sorted(
        places.items(),
        key=lambda entry: (
            -len(entry[1]),
            entry[0].path,
            rule_order(entry[0].assignment),
        ),
    )
    return {
        "by_rule": [
            {"rule": _deciding_rule(assignment), "paths": by_rule[assignment]}
            for assignment in sorted(by_rule, key=rule_order)
        ],
        "paths": _cut(
            paths,
            top,
            lambda entry: _ignored_path(entry[0], _checkout_names(entry[1], top)),
        ),
    }


# What `explain` shows.


def _explanation(explanation: Explanation) -> dict:
    assignment, file = explanation.assignment, explanation.file
    layer = assignment.layer if assignment else None
    if explanation.is_directory:
        path_type = "directory"
        path = f"{explanation.path or '.'}/"
        pattern = exact_pattern(path) if explanation.path else None
    else:
        path_type = "special-file" if explanation.is_special_file else "file"
        path = explanation.path
        is_git_data = file is None and layer == HISTORY.name
        pattern = None if is_git_data else exact_pattern(path)
    has_no_effect = file is not None and layer == HISTORY.name
    files = [file] if file is not None else explanation.files
    return {
        "project": _project(explanation.project),
        "checkout": _checkout_name(explanation.checkout.worktree),
        "checkout_path": portable_path(str(explanation.checkout.path)),
        "path": portable_path(path),
        "path_type": path_type,
        "pattern": pattern,
        "layer": layer,
        "ignored": assignment is not None and layer is None,
        "reason": assignment.reason if assignment else None,
        "rule": _deciding_rule(assignment) if assignment else None,
        "included_by": _names(layers_from(layer)),
        "rule_without_effect": (
            _project_rule(file.facts.rule) if has_no_effect else None
        ),
        "gitignore_rule": _gitignore_rule(_find_gitignore_rule(explanation)),
        "content": _content(files),
        "ignored_paths": _cut(
            explanation.ignored,
            _MAX_LISTED,
            lambda ignored: _ignored_path(ignored, None),
        ),
        "problems": _notices(explanation.problems, [], top=_MAX_LISTED),
        "notes": _notices(explanation.notes, [], top=_MAX_LISTED),
    }


def _find_gitignore_rule(explanation: Explanation) -> GitignoreRule | None:
    project, path = explanation.project, explanation.path
    if not project.is_repository or not path:
        return None
    try:
        rules = gitignore_rules(
            explanation.checkout.path,
            [path],
            include_tracked=explanation.is_directory,
        )
    except GitError:
        return None
    return rules.get(path)
