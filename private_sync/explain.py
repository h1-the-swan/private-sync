"""Find out why one path of a Project is in its Layer."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from private_sync.checkout import (
    SPECIAL_FILE,
    CheckoutScan,
    IgnoredPath,
    Notice,
    ScannedFile,
    scan_checkout,
)
from private_sync.discovery import is_repo
from private_sync.layers import HISTORY, Assignment
from private_sync.paths import display_path
from private_sync.plan import ProjectError
from private_sync.rules import RULES_FILE_NAME, Rules, load_rules


class ExplainError(Exception):
    """There is nothing to explain at the path."""


@dataclass
class Explanation:
    """What a backup does with a path, which is relative to its Checkout, with "/".

    `assignment` is None for a directory whose files are assigned one by one, and for a
    special file. `file` is None for a directory, an Ignored file and a special file.
    `files` and `ignored` are what a directory holds, without the directory itself.
    """

    project: Path
    rules: Rules
    scan: CheckoutScan
    path: str
    is_directory: bool
    assignment: Assignment | None
    file: ScannedFile | None
    files: list[ScannedFile]
    ignored: list[IgnoredPath]
    notes: list[Notice]
    problems: list[Notice]

    @property
    def is_special_file(self) -> bool:
        return not self.is_directory and self.assignment is None


def explain_path(path: Path, project: Path | None = None) -> Explanation:
    """Explain a path with the same scan and Rules as a plan of its Project.

    Without `project`, the Project is the nearest git repository above the path, or
    else the nearest directory with a Rules file. Raises ExplainError or ProjectError if
    the path or the Project can't be used, and RulesError.
    """
    try:
        absolute = _without_symlinks_above(path)
        is_directory = stat.S_ISDIR(os.lstat(absolute).st_mode)
    except (OSError, RuntimeError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        raise ExplainError(f"{display_path(str(path))}: {reason}") from exc

    root = _find_project(absolute) if project is None else _resolve(project)
    if not absolute.is_relative_to(root):
        raise ExplainError(
            f"{display_path(str(absolute))} isn't in {display_path(str(root))}"
        )
    rules = load_rules(root)
    relative = absolute.relative_to(root)
    name = "" if absolute == root else relative.as_posix()
    if is_repo(root) and relative.parts[:1] == (".git",):
        scan = CheckoutScan(root, is_repo(root))
        git_data = Assignment(
            HISTORY.name, "git's own data, saved as part of the history"
        )
        return Explanation(
            root, rules, scan, name, is_directory, git_data, None, [], [], [], []
        )
    if ".git" in relative.parts:
        raise ExplainError(
            f"{display_path(name)} is git data of a nested repository, which isn't "
            "looked at yet"
        )
    scan = scan_checkout(root, rules, within=name)
    return _explain(root, rules, scan, name, is_directory)


def _explain(
    project: Path, rules: Rules, scan: CheckoutScan, path: str, is_directory: bool
) -> Explanation:
    inside = f"{path}/" if path else ""
    own_ignored = next(
        (
            ignored.assignment
            for ignored in scan.ignored
            if ignored.path in (path, inside) and path
        ),
        None,
    )
    file = next((file for file in scan.files if file.path == path), None)
    is_special = any(
        note.path == path and note.code == SPECIAL_FILE for note in scan.notes
    )
    if not (is_directory or own_ignored or file or is_special):
        reasons = [problem.message for problem in scan.problems] or ["not found"]
        raise ExplainError(f"{display_path(path)}: {reasons[0]}")
    return Explanation(
        project=project,
        rules=rules,
        scan=scan,
        path=path,
        is_directory=is_directory,
        assignment=file.assignment if file else own_ignored,
        file=file,
        files=[found for found in scan.files if found is not file],
        ignored=(
            [
                ignored
                for ignored in scan.ignored
                if ignored.path.startswith(inside) and ignored.path != inside
            ]
            if is_directory
            else []
        ),
        notes=[] if is_special else scan.notes,
        problems=scan.problems,
    )


def _without_symlinks_above(path: Path) -> Path:
    """The absolute path, where only the last part may be a symlink."""
    if path.name in ("", ".."):
        return path.resolve(strict=True)
    return path.parent.resolve(strict=True) / path.name


def _resolve(project: Path) -> Path:
    try:
        root = project.resolve(strict=True)
        next(root.iterdir(), None)
    except (OSError, RuntimeError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        raise ProjectError(
            f"can't read {display_path(str(project))}: {reason}"
        ) from exc
    return root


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
        "directory that you back up, name that directory with --project"
    )
