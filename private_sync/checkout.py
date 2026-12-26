"""Find the files of one Checkout and assign each to a Layer."""

from __future__ import annotations

import os
import stat
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from private_sync.built_in_ignores import ignored_directory, ignored_file
from private_sync.discovery import is_repo
from private_sync.git_status import (
    GitError,
    check_checkout,
    git_status,
    hidden_edits,
    index_entries,
)
from private_sync.layers import (
    HISTORY,
    Assignment,
    FileFacts,
    GitState,
    assign,
    depends_on_text,
)

_TEXT_CHECK_BYTES = 8000


@dataclass(frozen=True, slots=True)
class ScannedFile:
    """A file or symlink in a Layer. `path` is relative to the Checkout, with "/".

    A file in the `history` Layer is covered by git's history and needs no copy.
    """

    path: str
    facts: FileFacts
    assignment: Assignment


@dataclass(frozen=True, slots=True)
class IgnoredPath:
    """An Ignored file, or a directory (ending in "/") that is Ignored whole."""

    path: str
    assignment: Assignment


@dataclass(frozen=True, slots=True)
class Notice:
    """Something to tell the user. `code` is stable, and `message` may be reworded.

    `path` is relative to the Checkout, and "" when the notice is about all of it.
    """

    code: str
    path: str
    message: str


GIT_FAILED = "git-failed"
NESTED_REPOSITORY = "nested-repository"
SPECIAL_FILE = "special-file"
UNREADABLE = "unreadable"


@dataclass
class CheckoutScan:
    """What a Checkout holds. A backup of it is incomplete if there are `problems`.

    `worktree` is git's name for a linked worktree, and None for the main checkout.
    """

    root: Path
    worktree: str | None
    is_repository: bool
    files: list[ScannedFile] = field(default_factory=list)
    ignored: list[IgnoredPath] = field(default_factory=list)
    problems: list[Notice] = field(default_factory=list)
    notes: list[Notice] = field(default_factory=list)


def scan_checkout(
    root: Path, *, worktree: str | None = None, leave_out: Collection[Path] = ()
) -> CheckoutScan:
    """Assign every file below `root`, a resolved path. The result is sorted by path.

    `worktree` is git's name for a linked worktree. Directories in `leave_out`, such as
    other Checkouts, aren't searched.

    If git fails, that is a problem in the result, and the files are assigned like those
    of a plain directory.
    """
    # A linked worktree that has lost its `.git` file is one where git fails.
    scan = CheckoutScan(root, worktree, worktree is not None or is_repo(root))
    inside = {str(path.relative_to(root)) for path in leave_out if root in path.parents}
    git_view: _GitView | None = None
    if scan.is_repository:
        try:
            git_view = _GitView(root)
        except GitError as exc:
            scan.problems.append(git_failure(exc))
    _Walk(scan, git_view, inside).run()
    for found in (scan.files, scan.ignored, scan.problems, scan.notes):
        found.sort(key=lambda item: item.path)
    return scan


def git_failure(error: GitError) -> Notice:
    return Notice(GIT_FAILED, "", f"git failed: {error}")


class _GitView:
    """What git says about the files of a Checkout. Raises GitError."""

    def __init__(self, root: Path) -> None:
        check_checkout(root)
        entries = index_entries(root)
        self.submodules = {entry.path for entry in entries if entry.is_submodule}
        self.gitignored_directories: set[str] = set()
        self._states = {
            entry.path: GitState.CLEAN for entry in entries if not entry.is_submodule
        }
        kept = set(self.submodules)
        for path, status in git_status(root).items():
            if status == "!!" and path.endswith("/"):
                self.gitignored_directories.add(path.removesuffix("/"))
            elif path.endswith("/"):
                kept.add(path.removesuffix("/"))
            elif status == "!!":
                self._states[path] = GitState.GITIGNORED
            elif status == "??":
                self._states[path] = GitState.UNTRACKED
            else:
                self._states[path] = GitState.MODIFIED
        for path in hidden_edits(root, entries):
            self._states[path] = GitState.HIDDEN_EDIT
        kept.update(
            path
            for path, state in self._states.items()
            if state is not GitState.GITIGNORED
        )
        self._kept_directories = _with_parents(kept)

    def state(self, path: str) -> GitState | None:
        """The state of a file that git reports by name."""
        return self._states.get(path)

    def keeps(self, directory: str) -> bool:
        """Whether a directory holds tracked or untracked files."""
        return directory in self._kept_directories


def _with_parents(paths: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for path in paths:
        while path and path not in found:
            found.add(path)
            path = path.rpartition("/")[0]
    return found


@dataclass(frozen=True, slots=True)
class _Directory:
    """A directory to visit, with what its files take over from the ones above it."""

    path: str
    git_state: GitState
    built_in_ignore: str | None = None

    def child(self, name: str) -> str:
        return f"{self.path}/{name}" if self.path else name


class _Walk:
    def __init__(
        self, scan: CheckoutScan, git_view: _GitView | None, leave_out: set[str]
    ) -> None:
        self._scan = scan
        self._git = git_view
        self._leave_out = leave_out
        self._root = str(scan.root)

    def run(self) -> None:
        # A file that git doesn't mention, such as one created since, is untracked.
        state = GitState.NO_GIT if self._git is None else GitState.UNTRACKED
        to_visit = [_Directory("", state)]
        while to_visit:
            to_visit.extend(self._visit(to_visit.pop()))

    def _absolute(self, path: str) -> str:
        return os.path.join(self._root, path)

    def _visit(self, directory: _Directory) -> list[_Directory]:
        """Record a directory's files, and return its subdirectories to visit."""
        try:
            with os.scandir(self._absolute(directory.path)) as found:
                entries = list(found)
        except FileNotFoundError:
            return []
        except OSError as exc:
            self._unreadable(f"{directory.path}/", exc)
            return []

        has_git = any(entry.name == ".git" for entry in entries)
        if directory.path:
            directory = self._look_inside(directory, has_git)
            if directory.built_in_ignore is not None and not (
                self._git and self._git.keeps(directory.path)
            ):
                self._ignore(f"{directory.path}/", directory.built_in_ignore)
                return []

        subdirectories: list[_Directory] = []
        for entry in entries:
            if entry.name == ".git" and (directory.path or self._scan.is_repository):
                continue
            path = directory.child(entry.name)
            if entry.is_dir(follow_symlinks=False):
                if path not in self._leave_out:
                    subdirectories.append(replace(directory, path=path))
            else:
                self._add_file(entry, path, directory)
        return subdirectories

    def _look_inside(self, directory: _Directory, has_git: bool) -> _Directory:
        path = directory.path
        state = directory.git_state
        if self._git and path in self._git.gitignored_directories:
            state = GitState.GITIGNORED
        is_submodule = self._git is not None and path in self._git.submodules
        if is_submodule or (has_git and state is GitState.UNTRACKED):
            state = GitState.NESTED
        if has_git:
            self._scan.problems.append(
                Notice(
                    NESTED_REPOSITORY,
                    path,
                    "nested repository: its files are counted, but its git history, "
                    "and which of its files are tracked, aren't looked at yet",
                )
            )
        if has_git or is_submodule:
            # Its name, or that of a directory above it, says nothing about its files.
            return _Directory(path, state)
        ignored_by = directory.built_in_ignore or ignored_directory(
            self._absolute(path)
        )
        return _Directory(path, state, ignored_by)

    def _add_file(
        self, entry: os.DirEntry[str], path: str, directory: _Directory
    ) -> None:
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError as exc:
            self._unreadable(path, exc)
            return
        is_regular = stat.S_ISREG(info.st_mode)
        if not is_regular and not stat.S_ISLNK(info.st_mode):
            self._scan.notes.append(
                Notice(
                    SPECIAL_FILE, path, "a socket, pipe or device, which isn't saved"
                )
            )
            return

        state = self._git.state(path) if self._git else None
        facts = FileFacts(
            git_state=state or directory.git_state,
            size=info.st_size,
            built_in_ignore=directory.built_in_ignore or ignored_file(entry.name),
            in_linked_worktree=self._scan.worktree is not None,
        )
        if is_regular and depends_on_text(facts):
            facts = replace(facts, is_text=_is_text(entry.path))
        assignment = assign(facts)
        if assignment.layer is None:
            self._scan.ignored.append(IgnoredPath(path, assignment))
            return
        self._scan.files.append(ScannedFile(path, facts, assignment))
        if (
            is_regular
            and assignment.layer != HISTORY.name
            and not os.access(entry.path, os.R_OK)
        ):
            self._unreadable(path)

    def _ignore(self, path: str, rule: str) -> None:
        assignment = Assignment(None, "built-in ignore", rule)
        self._scan.ignored.append(IgnoredPath(path, assignment))

    def _unreadable(self, path: str, error: OSError | None = None) -> None:
        reason = f": {error.strerror}" if error else ""
        self._scan.problems.append(Notice(UNREADABLE, path, f"can't be read{reason}"))


def _is_text(path: str) -> bool:
    """Whether the first bytes hold no NUL. An unreadable file doesn't count as text."""
    try:
        with open(path, "rb") as file:
            return b"\0" not in file.read(_TEXT_CHECK_BYTES)
    except OSError:
        return False
