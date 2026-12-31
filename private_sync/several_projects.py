"""Find all Projects under a directory, and work on one after the other."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generic, TypeVar

from private_sync.checkout import UNREADABLE, Notice
from private_sync.discovery import discover_repos, search_below
from private_sync.errors import (
    GIT_NOT_FOUND,
    NO_PROJECTS,
    CodedError,
    path_error_code,
)
from private_sync.paths import absolute_path, display_path
from private_sync.project import Project, combine_projects, resolve_project
from private_sync.stop_signals import Stopped, StopSignals, stop_signals

NOT_SEARCHED = "not-searched"
OUTSIDE_PROJECTS = "outside-projects"
_NOT_FOUND = "Any Project in it isn't included"
# How many of them an error message names.
_MAX_UNSEARCHED = 20

_Done = TypeVar("_Done")


@dataclass(frozen=True)
class FoundProject:
    """A Project, or the error that came up when looking at `path`."""

    path: Path
    project: Project | None = None
    error: Exception | None = None


@dataclass
class FoundProjects:
    """The Projects under `directory`, a resolved path, sorted by path.

    `unsearched` are directories that can't be searched, each with the reason, and
    `ignored` those that weren't because of a built-in ignore. `outside` are files and
    directories in none of the Projects. All these paths are relative to `directory`.
    """

    directory: Path
    projects: list[FoundProject]
    unsearched: dict[str, str] = field(default_factory=dict)
    ignored: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)

    @property
    def notes(self) -> list[Notice]:
        """Those that may hide a Project come first, as a long list gets cut."""
        return [
            *(
                Notice(UNREADABLE, path, f"can't be searched: {reason}. {_NOT_FOUND}")
                for path, reason in self.unsearched.items()
            ),
            *(
                Notice(
                    NOT_SEARCHED,
                    path,
                    f"not searched because of a built-in ignore. {_NOT_FOUND}",
                )
                for path in self.ignored
            ),
            *(
                Notice(OUTSIDE_PROJECTS, path, "in no git repository, so not included")
                for path in self.outside
            ),
        ]

    def short_path(self, path: Path) -> str:
        """A path relative to `directory`, if it is inside."""
        if path.is_relative_to(self.directory):
            path = path.relative_to(self.directory)
        return str(path)


def find_projects(directory: Path) -> FoundProjects:
    """Find every Project that has a Checkout or bare repository under a directory.

    Raises CodedError if there is none, or if the directory or git can't be used.
    """
    try:
        source = directory.resolve(strict=True)
        next(source.iterdir(), None)
        discovery = discover_repos(source)
    except (OSError, RuntimeError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        message = f"can't read {display_path(str(directory))}: {reason}"
        raise CodedError(message, path_error_code(exc)) from exc
    if shutil.which("git") is None:
        # Without it, each worktree would look like a Project of its own.
        raise CodedError("git isn't installed, or not in the PATH", GIT_NOT_FOUND)

    starts = list(discovery.repos)
    unreadable = list(discovery.unreadable)
    ignored = list(discovery.ignored)
    projects: list[Project] = []
    failed: list[FoundProject] = []
    seen: set[Path] = set()
    while starts:
        start = starts.pop(0)
        if start.resolve() in seen:
            continue
        seen.add(start.resolve())
        try:
            project = resolve_project(start)
        except Exception as exc:
            failed.append(FoundProject(start, error=exc))
            continue
        projects.append(project)
        is_beside = project.is_bare and project.root != project.git_directory
        if is_beside and start.resolve() == project.root:
            # Unlike a main checkout, this directory has no content of the Project, so
            # an independent repository in it isn't a nested one.
            beside = search_below(start)
            starts += beside.repos
            unreadable += beside.unreadable
            ignored += beside.ignored

    unique = _unique(projects)
    for project in unique:
        project.named.append(absolute_path(directory))
    found = [FoundProject(project.root, project) for project in unique]
    result = FoundProjects(
        source,
        sorted(
            [*found, *failed],
            key=lambda item: (
                item.path,
                str(item.project.git_directory) if item.project else "",
            ),
        ),
    )
    result.unsearched = {
        result.short_path(path): reason for path, reason in sorted(unreadable)
    }
    result.ignored = [f"{result.short_path(path)}/" for path in sorted(ignored)]
    result.outside = discovery.outside
    if not result.projects:
        message = f"there is no git repository under {display_path(str(source))}"
        raise CodedError(message + _describe_unsearched(result), NO_PROJECTS)
    return result


def _describe_unsearched(found: FoundProjects) -> str:
    """The end of an error message, on lines of its own."""
    closed = [
        f"{display_path(path)}: {reason}" for path, reason in found.unsearched.items()
    ]
    text = ""
    for title, lines in (
        ("These directories can't be searched", closed),
        ("Not searched because of a built-in ignore", map(display_path, found.ignored)),
    ):
        shown = [f"\n  {line}" for line in lines]
        if len(shown) > _MAX_UNSEARCHED:
            more = len(shown) - _MAX_UNSEARCHED
            shown[_MAX_UNSEARCHED:] = [f"\n  and {more:,} more"]
        if shown:
            text += f"{'' if text else '.'}\n{title}:" + "".join(shown)
    return text


def _unique(projects: list[Project]) -> list[Project]:
    """Each Project once, although several of its Checkouts were found."""
    groups: dict[Path | None, list[Project]] = {}
    for project in projects:
        groups.setdefault(project.git_directory, []).append(project)
    combined = [combine_projects(group) for group in groups.values()]
    # A worktree with a damaged `.git` looks like a Project, but git lists it.
    linked = {checkout.path for project in combined for checkout in project.worktrees}
    return [project for project in combined if project.root not in linked]


@dataclass
class Result(Generic[_Done]):
    """What became of a Project. `done` is what the work on it returned.

    If the run was stopped, `done` and `error` are both None for the Project it was at,
    and `was_started` is False for those after it.
    """

    path: Path
    was_started: bool = False
    done: _Done | None = None
    error: Exception | None = None


def work_on_each(
    found: FoundProjects,
    work: Callable[[Project, StopSignals], _Done],
    report_error: Callable[[Path, Exception], None],
) -> tuple[list[Result[_Done]], str | None]:
    """Work on every Project in turn, whatever happens to the others.

    `work` can raise anything, and gets the signals to postpone when it is nearly done.
    `report_error` is called at once for a Project that failed. Returns the results, and
    what stopped the run early, or None.
    """
    results: list[Result[_Done]] = [Result(item.path) for item in found.projects]
    try:
        for item, result in zip(found.projects, results, strict=True):
            with stop_signals() as signals:
                result.was_started = True
                if item.project is None:
                    result.error = item.error
                else:
                    try:
                        result.done = work(item.project, signals)
                    except Exception as exc:
                        result.error = exc
                signals.postpone()
                if result.error is not None:
                    report_error(result.path, result.error)
            if signals.received is not None:
                is_interrupt = signals.received == "SIGINT"
                by = "Ctrl-C" if is_interrupt else signals.received
                return results, f"stopped by {by}"
    except Stopped as exc:
        return results, str(exc)
    except KeyboardInterrupt:
        return results, "stopped by Ctrl-C"
    return results, None
