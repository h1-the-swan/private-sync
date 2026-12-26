"""Find the Project that a path belongs to, and all its Checkouts."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.checkout import GIT_FAILED, Notice
from private_sync.discovery import is_git_directory, is_repo
from private_sync.errors import CodedError, path_error_code
from private_sync.git_status import GitError, run_git
from private_sync.paths import display_path
from private_sync.rules import RULES_FILE_NAME

MOVED_WORKTREE = "moved-worktree"
OUTSIDE_CHECKOUTS = "outside-checkouts"
UNLISTED_CHECKOUT = "unlisted-checkout"

_MAX_NAMES = 5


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
    """

    root: Path
    git_directory: Path | None
    main: Checkout | None
    worktrees: list[Checkout] = field(default_factory=list)
    missing: list[MissingCheckout] = field(default_factory=list)
    problems: list[Notice] = field(default_factory=list)
    notes: list[Notice] = field(default_factory=list)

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
    Checkout. If git rejects the `.git` of `path`, the Project is that directory alone,
    and scanning it reports the failure. Raises ProjectError if `path` can't be read.
    """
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
    try:
        return _resolve_repository(start)
    except GitError:
        if has_git:
            return Project(start, start / ".git", Checkout(start))
        return Project(start, start, None)


def combine_projects(projects: Sequence[Project]) -> Project:
    """One Project from those that several paths with the same git directory gave.

    A path can know what git has no record of: the new place of a moved worktree, or the
    main checkout of a git directory that is kept elsewhere.
    """
    combined = next((item for item in projects if item.main is not None), projects[0])
    for project in projects:
        if project is combined:
            continue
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
        f"{display_path(str(path))} isn't in git's list of worktrees, so its "
        "files aren't counted. It may be a copy of another Checkout",
    )


def _resolve_repository(start: Path) -> Project:
    own_git_directory = _git_directory(start, "--git-dir")
    dot_git = start / ".git"
    if dot_git.is_dir():
        expected = _real(dot_git)
    else:
        # git fails if a `.git` file is damaged, so there is nothing to compare.
        expected = own_git_directory if dot_git.exists() else start
    if own_git_directory != expected:
        # git skipped a damaged one and found that of a parent directory.
        raise GitError("git doesn't accept its `.git` as the repository of this path")
    git_directory = _git_directory(start, "--git-common-dir")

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
    elif is_bare and not (
        # `core.bare` was set by mistake on a repository with a main checkout.
        git_directory.name == ".git"
        and (git_directory / "index").exists()
    ):
        return None
    elif git_directory.name == ".git":
        path = git_directory.parent
    elif start is not None:
        path = start
    else:
        return MissingCheckout(
            None,
            None,
            "git doesn't record where it is, because its git directory is kept "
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
        message = f"git failed: can't read its list of worktrees: {exc.strerror}"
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
    dot_git = checkout / ".git"
    if not dot_git.is_dir():
        try:
            content = os.fsdecode(dot_git.read_bytes())
        except OSError:
            return None
        if not content.startswith("gitdir: "):
            return None
        target = content.removeprefix("gitdir: ").rstrip("\n")
        dot_git = checkout / target
    return _real(dot_git) if (dot_git / "HEAD").exists() else None


def _note_files_outside_checkouts(project: Project) -> None:
    """Mention files beside a bare repository, which belong to no Checkout."""
    assert project.git_directory is not None
    directory = project.git_directory.parent
    if _linked_git_directory(directory) != project.git_directory:
        return
    covered = {project.git_directory, *(item.path for item in project.checkouts)}
    outside = sorted(_outside(directory, covered))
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


def _outside(directory: Path, covered: set[Path], prefix: str = "") -> Iterator[str]:
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for entry in entries:
        path = Path(entry.path)
        if path in covered or (not prefix and entry.name in (".git", RULES_FILE_NAME)):
            continue
        if entry.is_dir(follow_symlinks=False):
            name = f"{prefix}{entry.name}/"
            if any(item.is_relative_to(path) for item in covered):
                yield from _outside(path, covered, name)
            else:
                yield name
        else:
            yield prefix + entry.name
