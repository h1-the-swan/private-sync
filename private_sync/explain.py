"""Find out why one path of a Project is in its Layer."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path

from private_sync.checkout import (
    SPECIAL_FILE,
    IgnoredPath,
    Notice,
    ScannedFile,
    git_failure,
)
from private_sync.discovery import is_repo
from private_sync.errors import (
    PATH_NOT_FOUND,
    PATH_OUTSIDE_PROJECT,
    PATH_UNREADABLE,
    PROJECT_NOT_FOUND,
    CodedError,
    path_error_code,
)
from private_sync.git_history import try_git_record
from private_sync.layers import HISTORY, Assignment, GitState, assign_by_rule
from private_sync.nested import scan_with_nested
from private_sync.paths import display_path
from private_sync.plan import unused_ignore_file
from private_sync.project import Checkout, Project, resolve_project
from private_sync.rules import RULES_FILE_NAME, Rules, load_rules
from private_sync.saved_state import checkout_directory


class ExplainError(CodedError):
    """There is nothing to explain at the path."""


@dataclass
class Explanation:
    """What a backup does with a path, which is relative to its Checkout, with "/".

    `assignment` is None for a directory whose files are assigned one by one, and for a
    special file. `file` is None for a directory, an Ignored file and a special file.
    `files` and `ignored` are what a directory holds, without the directory itself.
    """

    project: Project
    checkout: Checkout
    rules: Rules
    path: str
    is_directory: bool
    assignment: Assignment | None = None
    file: ScannedFile | None = None
    files: list[ScannedFile] = field(default_factory=list)
    ignored: list[IgnoredPath] = field(default_factory=list)
    notes: list[Notice] = field(default_factory=list)
    problems: list[Notice] = field(default_factory=list)

    @property
    def is_special_file(self) -> bool:
        return not self.is_directory and self.assignment is None


def explain_path(path: Path, project_path: Path | None = None) -> Explanation:
    """Explain a path with the same scan and Rules as a plan of its Project.

    Without `project_path`, the Project is that of the nearest Checkout above the path,
    or else the nearest directory with a Rules file. Raises ExplainError or ProjectError
    if the path or the Project can't be used, and RulesError.
    """
    try:
        absolute = _without_symlinks_above(path)
        is_directory = stat.S_ISDIR(os.lstat(absolute).st_mode)
    except (OSError, RuntimeError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        message = f"{display_path(str(path))}: {reason}"
        raise ExplainError(message, path_error_code(exc)) from exc
    project = resolve_project(project_path or _find_project(absolute))
    checkout = _find_checkout(project, absolute)
    rules = load_rules(project.root)

    parts = absolute.relative_to(checkout.path).parts
    explanation = Explanation(project, checkout, rules, "/".join(parts), is_directory)
    explanation.notes.extend(unused_ignore_file(project.root))
    if ".git" in parts:
        around = "/".join(parts[: parts.index(".git")])
        explanation.assignment = _reason_to_leave_out(explanation, around) or (
            Assignment(HISTORY.name, "git's own data, saved as part of the history")
        )
    else:
        _scan(explanation)
    return explanation


def _reason_to_leave_out(explanation: Explanation, nested: str) -> Assignment | None:
    """The Rule that leaves out a nested repository with its history, if one does."""
    rule = explanation.rules.match(nested, is_directory=True) if nested else None
    return assign_by_rule(rule) if rule is not None and rule.layer is None else None


def _scan(explanation: Explanation) -> None:
    """Fill in an explanation with what a scan of its path finds."""
    path = explanation.path
    try_git_record(explanation.project)
    git_error = explanation.project.git_error
    full = scan_with_nested(
        explanation.checkout.path,
        explanation.rules,
        directory=checkout_directory(explanation.checkout.worktree),
        worktree=explanation.checkout.worktree,
        leave_out=explanation.project.separate_directories,
        within=path,
        without_git=None if git_error is None else GitState.NO_GIT,
    )
    scan = full.scan
    if git_error is not None:
        scan.problems.append(git_failure(git_error))
    for nested in full.nested:
        if nested.project.git_error is not None:
            problem = git_failure(nested.project.git_error)
            scan.problems.append(replace(problem, path=nested.path))
    explanation.problems = scan.problems
    if explanation.is_directory:
        inside = f"{path}/" if path else ""
        explanation.files = scan.files
        explanation.notes += scan.notes
        for ignored in scan.ignored:
            if path and ignored.path == inside:
                explanation.assignment = ignored.assignment
            elif ignored.path.startswith(inside):
                explanation.ignored.append(ignored)
        return

    explanation.file = next((file for file in scan.files if file.path == path), None)
    found = explanation.file or next(
        (ignored for ignored in scan.ignored if ignored.path == path), None
    )
    if found is not None:
        explanation.assignment = found.assignment
    elif not any(note.code == SPECIAL_FILE for note in scan.notes):
        if scan.problems:
            message = f"{display_path(path)}: {scan.problems[-1].message}"
            raise ExplainError(message, PATH_UNREADABLE)
        message = f"{display_path(path)}: it has just vanished"
        raise ExplainError(message, PATH_NOT_FOUND)


def _without_symlinks_above(path: Path) -> Path:
    """The absolute path, where only the last part may be a symlink."""
    if path.name in ("", ".."):
        return path.resolve(strict=True)
    return path.parent.resolve(strict=True) / path.name


def _find_project(path: Path) -> Path:
    candidates = [path, *path.parents]
    for directory in candidates:
        if is_repo(directory):
            return directory
    for directory in candidates:
        if (directory / RULES_FILE_NAME).is_file():
            return directory
    raise ExplainError(
        f"{display_path(str(path))} isn't in a git repository. If it is in a plain "
        "directory that you back up, name that directory with --project",
        PROJECT_NOT_FOUND,
    )


def _find_checkout(project: Project, path: Path) -> Checkout:
    """The innermost Checkout that holds a path."""
    holders = [
        checkout for checkout in project.checkouts if path.is_relative_to(checkout.path)
    ]
    if not holders:
        raise ExplainError(
            f"{display_path(str(path))} isn't in a Checkout of the Project "
            f"{display_path(str(project.root))}",
            PATH_OUTSIDE_PROJECT,
        )
    return max(holders, key=lambda checkout: len(checkout.path.parts))
