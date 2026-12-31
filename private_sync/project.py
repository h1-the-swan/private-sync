"""Find the Project that a path belongs to, and all its Checkouts."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.checkout import GIT_FAILED, Notice
from private_sync.discovery import dot_git_target, is_git_directory, is_repo
from private_sync.errors import GIT_NOT_FOUND, CodedError, path_error_code
from private_sync.git_status import GitError, run_git
from private_sync.paths import absolute_path, display_path
from private_sync.rules import RULES_FILE_NAME

MOVED_WORKTREE = "moved-worktree"
OUTSIDE_CHECKOUTS = "outside-checkouts"
UNLISTED_CHECKOUT = "unlisted-checkout"

_MAX_NAMES = 5

# What git and its extensions keep at the top of a git directory, by
# gitrepository-layout(5) and from what they do. Other names there are someone's files.
_OF_GIT = re.compile(
    r"objects|refs|reftable|logs|info|hooks|branches|remotes|worktrees|modules|common"
    r"|config(?:\.worktree)?|description|index|shallow|packed-refs|commondir|gitdir"
    r"|(?:.*_)?HEAD|AUTO_MERGE|BISECT_[A-Z_]+|[A-Z_]+_(?:MSG|EDITMSG|MODE|RR)"
    r"|rebase-(?:apply|merge)|sequencer|rr-cache|sharedindex\..*|fsmonitor--daemon.*"
    r"|gc\.(?:log|pid)|git-daemon-export-ok|cloneurl|.*\.lock"
    r"|lfs|annex|git-crypt|svn"
)


class ProjectError(CodedError):
    """The path can't be used as a Project."""


@dataclass(frozen=True, slots=True)
class Checkout:
    """A Checkout's resolved path. `worktree` is None for the main checkout.

    For a linked worktree it is git's own name, which can differ from the name of its
    directory and is unique in the Project.
    """

    path: Path
    worktree: str | None = None


@dataclass(frozen=True, slots=True)
class MissingCheckout:
    """A Checkout that git knows of, but whose files can't be found."""

    path: Path | None
    worktree: str | None
    reason: str


@dataclass
class Project:
    """A repository with its Checkouts, or a plain directory.

    `root` identifies the Project: the path of its main checkout, or `_bare_root` of a
    bare repository. `git_directory` is the one all Checkouts share. It is None
    for a plain directory, which is its own main checkout. `main` is None in a bare
    repository, and when the main checkout is in `missing`. `worktrees` and `missing`
    are sorted by git's name.

    `git_error` is set if git can't use the repository. The other values are then from
    looking at its files.

    `named` are paths that the user gave and that led here, absolute and not resolved.
    """

    root: Path
    git_directory: Path | None
    main: Checkout | None
    worktrees: list[Checkout] = field(default_factory=list)
    missing: list[MissingCheckout] = field(default_factory=list)
    problems: list[Notice] = field(default_factory=list)
    notes: list[Notice] = field(default_factory=list)
    git_error: GitError | None = None
    named: list[Path] = field(default_factory=list, compare=False)

    @property
    def is_repository(self) -> bool:
        return self.git_directory is not None

    @property
    def is_bare(self) -> bool:
        return (
            self.is_repository
            and self.main is None
            and all(checkout.worktree is not None for checkout in self.missing)
        )

    @property
    def kind(self) -> str:
        """The kind of Project, as the JSON documents name it."""
        if self.is_bare:
            return "bare-repository"
        return "repository" if self.is_repository else "directory"

    @property
    def checkouts(self) -> list[Checkout]:
        """The main checkout, if there is one, and then the linked worktrees."""
        return [*([self.main] if self.main else []), *self.worktrees]

    @property
    def separate_directories(self) -> list[Path]:
        """Directories that aren't part of a Checkout they are inside of: the other
        Checkouts and the git directory."""
        paths = [checkout.path for checkout in self.checkouts]
        return [*paths, self.git_directory] if self.git_directory else paths


def resolve_project(path: Path) -> Project:
    """Find the Project of a Checkout, a git directory or a plain directory.

    A directory without a `.git` of its own is a plain directory, even inside a
    Checkout. If git rejects the `.git` of `path`, the result says why. Raises
    ProjectError if `path` can't be read, or if it needs git and git can't be run.
    """
    project = _resolve_project(path)
    project.named.append(absolute_path(path))
    return project


def _resolve_project(path: Path) -> Project:
    try:
        start = path.resolve(strict=True)
        next(start.iterdir(), None)
    except (OSError, RuntimeError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        message = f"can't read {display_path(str(path))}: {reason}"
        raise ProjectError(message, path_error_code(exc)) from exc
    has_git = is_repo(start)
    if not has_git and not is_git_directory(start):
        return Project(start, None, Checkout(start))
    if shutil.which("git") is None:
        raise ProjectError("git isn't installed, or not in the PATH", GIT_NOT_FOUND)
    try:
        return _resolve_repository(start)
    except GitError as exc:
        project = _resolve_without_git(start, has_git=has_git)
        project.git_error = exc
        return project


def combine_projects(projects: Sequence[Project]) -> Project:
    """One Project from those that several paths with the same git directory gave.

    A path can know what git has no record of: the new place of a moved worktree, or the
    main checkout of a git directory that is kept elsewhere.
    """
    combined = next((item for item in projects if item.main is not None), projects[0])
    for project in projects:
        if project is combined:
            continue
        combined.named += project.named
        for notice in project.problems:
            if notice not in combined.problems:
                combined.problems.append(notice)
        for notice in project.notes:
            if notice not in combined.notes:
                combined.notes.append(notice)
        if project.main is not None and project.main != combined.main:
            combined.problems.append(_unlisted(project.main.path))
        for checkout in project.worktrees:
            if checkout in combined.worktrees:
                continue
            name = checkout.worktree
            if any(item.worktree == name for item in combined.worktrees):
                combined.problems.append(_unlisted(checkout.path))
                continue
            combined.worktrees.append(checkout)
            combined.missing = [
                item for item in combined.missing if item.worktree != name
            ]
    combined.worktrees.sort(key=lambda checkout: checkout.worktree or "")
    return combined


def _unlisted(path: Path) -> Notice:
    return Notice(
        UNLISTED_CHECKOUT,
        "",
        f"{display_path(str(path))}: its files aren't counted, because it isn't in "
        "git's list of worktrees. It may be a copy of another Checkout",
    )


def _resolve_repository(start: Path) -> Project:
    # One command for both, unless there is a line break in a path.
    options = ("--git-dir", "--git-common-dir")
    lines = run_git(start, "rev-parse", *options).split("\n")
    if len(lines) == 3:
        own_git_directory, git_directory = (_real(start / it) for it in lines[:2])
    else:
        own_git_directory, git_directory = (
            _git_directory(start, option) for option in options
        )
    dot_git = start / ".git"
    if dot_git.is_dir():
        expected = _real(dot_git)
    else:
        # git fails if a `.git` file is damaged, so there is nothing to compare.
        expected = own_git_directory if dot_git.exists() else start
    if own_git_directory != expected:
        # git skipped a damaged one and found that of a parent directory.
        raise GitError("git doesn't accept its `.git` as the repository of this path")

    is_main = dot_git.exists() and own_git_directory == git_directory
    main = _find_main(git_directory, start if is_main else None)
    if isinstance(main, Checkout):
        project = Project(main.path, git_directory, main)
    elif main is None:
        project = Project(_bare_root(git_directory), git_directory, None)
    else:
        root = main.path or git_directory
        project = Project(root, git_directory, None, missing=[main])

    _add_worktrees(project, start, own_git_directory)
    if project.is_bare:
        _note_files_outside_checkouts(project)
    elif dot_git.exists() and all(start != item.path for item in project.checkouts):
        project.problems.append(_unlisted(start))
    return project


def _resolve_without_git(start: Path, *, has_git: bool) -> Project:
    """The same as `_resolve_repository` as far as files show it, so that a damaged
    repository is still the same Project from each of its Checkouts."""
    own = dot_git_target(start / ".git") if has_git else start
    if own is None:
        # Nothing is left of the repository but what leads there.
        return Project(start, start / ".git", Checkout(start))
    git_directory = own
    with suppress(OSError):
        line = os.fsdecode((own / "commondir").read_bytes()).rstrip("\n")
        git_directory = _real(own / line)
    if not git_directory.is_dir():
        return Project(start, start / ".git", Checkout(start))
    config = b""
    with suppress(OSError):
        config = (git_directory / "config").read_bytes()
    is_bare = re.search(rb"^\s*bare\s*=\s*true\s*$", config, re.I | re.M) is not None
    if has_git and own == git_directory:
        project = Project(start, git_directory, Checkout(start))
    elif git_directory.name == ".git" and not is_bare:
        root = git_directory.parent
        project = Project(root, git_directory, Checkout(root))
    else:
        project = Project(_bare_root(git_directory), git_directory, None)
    _add_worktrees(project, start, own)
    if has_git and all(start != item.path for item in project.checkouts):
        project.problems.append(_unlisted(start))
    return project


def _bare_root(git_directory: Path) -> Path:
    """The path that identifies a bare repository.

    That is the directory holding it if it is kept there as `.git`, or as `.bare` with a
    `.git` file that points at it.
    """
    parent = git_directory.parent
    if git_directory.name == ".git" or (
        git_directory.name == ".bare" and _linked_git_directory(parent) == git_directory
    ):
        return parent
    return git_directory


def _git_directory(start: Path, option: str) -> Path:
    return _real(start / run_git(start, "rev-parse", option).removesuffix("\n"))


def _real(path: str | Path) -> Path:
    # Unlike Path.resolve, this accepts a loop of symlinks.
    return Path(os.path.realpath(path))


def is_in_main_checkout(git_directory: Path) -> bool:
    """Whether a git directory, given by its resolved path, belongs to a main checkout
    with an index around it. If `core.bare` is set there, that is a mistake."""
    return git_directory.name == ".git" and (git_directory / "index").exists()


def _find_main(
    git_directory: Path, start: Path | None
) -> Checkout | MissingCheckout | None:
    """The main checkout, or None for a bare repository.

    `start` is a directory whose `.git` is the shared git directory, if known.
    """
    setting = run_git(git_directory, "config", "--default=", "--get", "core.worktree")
    is_bare = run_git(git_directory, "rev-parse", "--is-bare-repository") == "true\n"
    if setting.strip():
        path = _real(git_directory / setting.removesuffix("\n"))
    elif is_bare and not is_in_main_checkout(git_directory):
        return None
    elif git_directory.name == ".git":
        path = git_directory.parent
    elif start is not None:
        path = start
    else:
        return MissingCheckout(
            None,
            None,
            "git doesn't record where it is if its git directory is kept "
            "elsewhere. Name the main checkout to include it",
        )
    reason = _unusable(path)
    return MissingCheckout(path, None, reason) if reason else Checkout(path)


def _add_worktrees(project: Project, start: Path, own_git_directory: Path) -> None:
    """Read git's records of linked worktrees, described in gitrepository-layout(5).

    `git worktree list` doesn't give the names, and can't separate paths safely before
    git 2.36.
    """
    assert project.git_directory is not None
    records = project.git_directory / "worktrees"
    try:
        names = sorted(entry.name for entry in os.scandir(records) if entry.is_dir())
    except FileNotFoundError:
        return
    except OSError as exc:
        message = (
            "linked worktrees may be missing, because git's list of them can't be "
            f"read: {exc.strerror}"
        )
        project.problems.append(Notice(GIT_FAILED, "", message))
        return
    for name in names:
        record = records / name
        found = _find_worktree(record, [item.path for item in project.checkouts])
        if isinstance(found, MissingCheckout) and own_git_directory == record:
            project.notes.append(
                Notice(
                    MOVED_WORKTREE,
                    "",
                    f"worktree {display_path(name)} was moved without telling git. "
                    "Run `git worktree repair` in it, or it is missing when starting "
                    "from another Checkout",
                )
            )
            found = Checkout(start, name)
        if isinstance(found, Checkout):
            project.worktrees.append(found)
        else:
            project.missing.append(found)


def _find_worktree(record: Path, taken: list[Path]) -> Checkout | MissingCheckout:
    name = record.name
    try:
        dot_git = os.fsdecode((record / "gitdir").read_bytes()).rstrip("\n")
    except OSError:
        dot_git = ""
    if not dot_git:
        return MissingCheckout(None, name, "git's record of it is damaged")
    path = _real(os.path.dirname(os.path.join(record, dot_git)))
    reason = _unusable(path)
    if reason is None:
        owner = _linked_git_directory(path)
        if path in taken or (owner is not None and owner != record):
            reason = "its directory now belongs to another repository or worktree"
    if reason is None:
        return Checkout(path, name)
    try:
        lock_reason = os.fsdecode((record / "locked").read_bytes()).strip()
    except OSError:
        return MissingCheckout(path, name, reason)
    lock = f"locked: {display_path(lock_reason)}" if lock_reason else "locked"
    return MissingCheckout(path, name, f"{reason} ({lock})")


def _unusable(path: Path) -> str | None:
    """Why a directory can't be a Checkout. It may be an unused mount."""
    try:
        with os.scandir(path) as entries:
            return None if any(entries) else "its directory is empty"
    except FileNotFoundError:
        return "its directory doesn't exist"
    except OSError as exc:
        return f"its directory can't be read: {exc.strerror}"


def _linked_git_directory(checkout: Path) -> Path | None:
    """The existing git directory that the `.git` of a Checkout stands for."""
    target = dot_git_target(checkout / ".git")
    return target if target is not None and (target / "HEAD").exists() else None


def _note_files_outside_checkouts(project: Project) -> None:
    """Mention files beside a bare repository or in its directory, which belong to no
    Checkout."""
    assert project.git_directory is not None
    covered = {item.path for item in project.checkouts}
    if project.root == project.git_directory:
        directory, of_git = project.root, _OF_GIT
    else:
        directory, of_git = project.git_directory.parent, re.compile(r"\.git")
        if _linked_git_directory(directory) != project.git_directory:
            return
        covered.add(project.git_directory)
    outside = sorted(_outside(directory, covered, of_git))
    if not outside:
        return
    names = ", ".join(display_path(name) for name in outside[:_MAX_NAMES])
    if len(outside) > _MAX_NAMES:
        names += f" and {len(outside) - _MAX_NAMES:,} more"
    project.notes.append(
        Notice(
            OUTSIDE_CHECKOUTS,
            "",
            f"in {display_path(str(directory))} but in no Checkout, so not counted: "
            f"{names}",
        )
    )


def _outside(
    directory: Path, covered: set[Path], of_git: re.Pattern[str], prefix: str = ""
) -> Iterator[str]:
    """What is below a directory and not in `covered`. The names that `of_git` matches
    are left out at the top."""
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for entry in entries:
        path = Path(entry.path)
        is_known = of_git.fullmatch(entry.name) or entry.name == RULES_FILE_NAME
        if path in covered or (not prefix and is_known):
            continue
        if entry.is_dir(follow_symlinks=False):
            name = f"{prefix}{entry.name}/"
            if any(item.is_relative_to(path) for item in covered):
                yield from _outside(path, covered, of_git, name)
            else:
                yield name
        else:
            yield prefix + entry.name
