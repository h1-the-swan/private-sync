"""Errors that stop `preview` and `explain`, each with a stable code."""

from __future__ import annotations

DIRECTORY_IS_PROJECT = "directory-is-project"
GIT_NOT_FOUND = "git-not-found"
INTERNAL_ERROR = "internal-error"
INTERRUPTED = "interrupted"
NESTED_GIT_DATA = "nested-git-data"
NO_PROJECTS = "no-projects"
OLD_IGNORE_FILE = "old-ignore-file"
OLD_USAGE = "old-usage"
PATH_NOT_FOUND = "path-not-found"
PATH_OUTSIDE_PROJECT = "path-outside-project"
PATH_UNREADABLE = "path-unreadable"
PROJECT_NOT_FOUND = "project-not-found"
RULES_INVALID = "rules-invalid"
RULES_UNREADABLE = "rules-unreadable"
USAGE = "usage"


class CodedError(Exception):
    """An error to report. `code` is stable, and the message may be reworded."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def path_error_code(error: Exception) -> str:
    return PATH_NOT_FOUND if isinstance(error, FileNotFoundError) else PATH_UNREADABLE
