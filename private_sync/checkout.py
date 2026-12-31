"""Find the files of one Checkout and assign each to a Layer."""

from __future__ import annotations

import os
import stat
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path

from private_sync.built_in_ignores import ignored_directory, ignored_file
from private_sync.conversions import Conversions
from private_sync.discovery import dot_git_target, is_git_directory, is_repo
from private_sync.git_names import git_name_in, is_git_name, is_refused_in_index
from private_sync.git_status import (
    GitError,
    IndexEntry,
    all_objects,
    check_checkout,
    filtered_files,
    filters_and_promisors,
    git_status,
    has_sparse_index,
    hidden_edits,
    index_entries,
)
from private_sync.layers import (
    HISTORY,
    Assignment,
    FileFacts,
    GitState,
    Rule,
    assign,
    assign_by_rule,
    built_in_assignment,
    depends_on_text,
)
from private_sync.lfs_pointers import Pointer, has_content_of, pointers_of
from private_sync.paths import display_path
from private_sync.rules import Rules

_TEXT_CHECK_BYTES = 8000


@dataclass(frozen=True, slots=True)
class ScannedFile:
    """A file or symlink in a Layer. `path` is relative to the Checkout, with "/".

    A file in the `history` Layer is covered by git's history and needs no copy.
    `modified_ns` is its modification time, and `mode` what `lstat` says. Neither has
    an influence on the Layer. `lfs_object`
    is the SHA-256 of a file that git has only a Git LFS pointer to, if it is unchanged.
    """

    path: str
    facts: FileFacts
    assignment: Assignment
    modified_ns: int = field(compare=False)
    mode: int = field(compare=False)
    lfs_object: str | None = None


@dataclass(frozen=True, slots=True)
class IgnoredPath:
    """An Ignored file, or an Ignored directory, whose path ends in "/".

    Everything in such a directory is Ignored too, apart from the files that the scan
    lists as being in a Layer. `has_history` says that the history has some of them.
    """

    path: str
    assignment: Assignment
    has_history: bool = False


@dataclass(frozen=True, slots=True)
class Notice:
    """Something to tell the user. `code` is stable, and `message` may be reworded.

    `path` is relative to the Checkout, and "" when the notice is about all of it.
    """

    code: str
    path: str
    message: str


GIT_FAILED = "git-failed"
NAME_LIKE_GIT = "name-like-git"
IGNORED_REPOSITORY = "ignored-bare-repository"
SPECIAL_FILE = "special-file"
UNREADABLE = "unreadable"


@dataclass(frozen=True, slots=True)
class NestedPlace:
    """Where a scan found another repository, whose files it leaves to another scan.

    `rule` is the Rule that applies to the directory. `is_bare` means that the directory
    is a git directory itself.
    """

    path: str
    rule: Rule | None = None
    is_bare: bool = False


@dataclass
class CheckoutScan:
    """What a Checkout holds. A backup of it is incomplete if there are `problems`.

    `worktree` is git's name for a linked worktree, and None for the main checkout.
    `directory` is where an Archive has the files. `filters` are the git filters in the
    config that change what git stores. With `git_failed`, nothing is known about
    unsaved content.

    `has_staged_content` is only right without `git_failed`.

    `nested` are the repositories in it, and `left_out` those that a Rule leaves out.
    `empty_submodules` are the paths of submodules without any files.
    """

    root: Path
    worktree: str | None
    is_repository: bool
    files: list[ScannedFile] = field(default_factory=list)
    ignored: list[IgnoredPath] = field(default_factory=list)
    problems: list[Notice] = field(default_factory=list)
    notes: list[Notice] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    git_failed: bool = False
    has_staged_content: bool = False
    directory: str = "main"
    nested: list[NestedPlace] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    empty_submodules: list[str] = field(default_factory=list)


def checkout_name(worktree: str | None) -> str:
    """What to call a Checkout in a sentence, given git's name for the worktree."""
    return checkout_name_to_quote(worktree and display_path(worktree))


def checkout_name_to_quote(worktree: str | None) -> str:
    """The same for a part of a longer name that goes through `display_path` as one."""
    return "the main checkout" if worktree is None else f"worktree {worktree}"


@dataclass(frozen=True, slots=True)
class OuterPlace:
    """Where a nested Checkout is in the one that the Rules are for.

    `rule` is the one that applies to its directory there. `in_linked_worktree` says
    that the outer one is a linked worktree.
    """

    path: str
    rule: Rule | None = None
    in_linked_worktree: bool = False


def scan_checkout(
    root: Path,
    rules: Rules,
    *,
    worktree: str | None = None,
    leave_out: Collection[Path] = (),
    within: str = "",
    without_git: GitState | None = None,
    outer: OuterPlace | None = None,
) -> CheckoutScan:
    """Assign every file below `root`, a resolved path. The result is sorted by path.

    `worktree` is git's name for a linked worktree. Directories in `leave_out`, such as
    other Checkouts, aren't searched. Other repositories aren't either, but are listed.

    With `within`, a path relative to `root`, only that file or directory is looked at.
    It is listed in the result even if a directory above it is Ignored.

    If git fails, that is a problem in the result, and the files are assigned like those
    of a plain directory. Only a built-in ignore still doesn't hide those that git lists
    as tracked, if it can do that much. `without_git` is the state that files get in
    place of asking git. GitState.NO_GIT stands for a repository that git can't use as a
    whole.

    `outer` is for a nested Checkout. The Rules see its files at their paths in the
    Checkout around it.
    """
    # A linked worktree that has lost its `.git` file is one where git fails.
    scan = CheckoutScan(root, worktree, worktree is not None or is_repo(root))
    others = {str(path.relative_to(root)) for path in leave_out if root in path.parents}
    git_view: _GitView | None = None
    scan.git_failed = scan.is_repository and without_git is GitState.NO_GIT
    if scan.is_repository and without_git is None:
        try:
            git_view = _GitView(root)
            scan.filters = git_view.filters
            scan.has_staged_content = git_view.has_staged_content
            refused = (path for path in git_view.refused if _is_in(path, within))
            scan.problems += map(_name_like_git, refused)
        except GitError as exc:
            scan.git_failed = True
            scan.problems.append(git_failure(exc))
    tracked = _tracked_files(root) if scan.git_failed else set()
    walk = _Walk(scan, git_view, tracked, rules, others, within, outer)
    walk.run(without_git or GitState.NO_GIT)
    for found in (scan.files, scan.ignored, scan.problems, scan.notes, scan.nested):
        found.sort(key=lambda item: item.path)
    return scan


def _tracked_files(root: Path) -> set[str]:
    """The files in the index of a Checkout whose repository git can't use otherwise.
    Empty if it can't read that either."""
    git_directory = dot_git_target(root / ".git")
    try:
        # git would need a copy of a sparse one, which can have no place outside of the
        # Project. The error of a nested repository can be just that.
        if git_directory is None or has_sparse_index(git_directory):
            return set()
        check_checkout(root)
        return {entry.path for entry in index_entries(root) if not entry.is_submodule}
    except GitError:
        return set()


def _name_like_git(path: str) -> Notice:
    message = (
        "`restore` leaves it out, even if the Archive has it, because some file "
        "systems and git take its name for `.git`. Rename it"
    )
    return Notice(NAME_LIKE_GIT, path, message)


def git_failure(error: GitError) -> Notice:
    message = (
        "all files are split by size, because git can't say which are unsaved. git "
        f"failed: {error}"
    )
    return Notice(GIT_FAILED, "", message)


_DIFFERENT_FROM_GIT = (
    GitState.MODIFIED,
    GitState.HIDDEN_EDIT,
    GitState.UNTRACKED,
)


class _GitView:
    """What git says about the files of a Checkout. Raises GitError."""

    def __init__(self, root: Path) -> None:
        check_checkout(root)
        entries = index_entries(root)
        self.filters, promisors = filters_and_promisors(root)
        self.has_staged_content = False
        # Paths by which git can't fill the index of a restored repository.
        self.refused = sorted(
            {entry.path for entry in entries if is_refused_in_index(entry.path)}
        )
        self.submodules = {entry.path for entry in entries if entry.is_submodule}
        self.gitignored_directories: set[str] = set()
        self._states = {
            entry.path: GitState.CLEAN for entry in entries if not entry.is_submodule
        }
        kept = set(self.submodules)
        differing: set[str] = set()
        for path, status in git_status(root, self.filters).items():
            if status[0] not in " ?!":
                self.has_staged_content = True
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
                if status == " M":
                    differing.add(path)
        for path in hidden_edits(root, entries, self.filters):
            self._states[path] = GitState.HIDDEN_EDIT
            differing.add(path)
        self._pointers: dict[str, Pointer] = {}
        # Only a partial clone can lack some, and asking for one of those would fail.
        here = all_objects(root) if promisors else None
        self._look_at_filtered(root, entries, differing, here)
        if here is not None:
            for entry in entries:
                is_clean = self._states.get(entry.path) is GitState.CLEAN
                if is_clean and entry.object_id not in here:
                    self._states[entry.path] = GitState.REMOTE_ONLY
        clean = [
            entry
            for entry in entries
            if entry.mode.startswith("100")
            and self._states[entry.path] is GitState.CLEAN
        ]
        changed = {
            path for path, state in self._states.items() if state in _DIFFERENT_FROM_GIT
        }
        self._conversions = Conversions(root, clean, changed)
        kept.update(
            path
            for path, state in self._states.items()
            if state is not GitState.GITIGNORED
        )
        self._kept_directories = _with_parents(kept)

    def _look_at_filtered(
        self,
        root: Path,
        entries: list[IndexEntry],
        differing: set[str],
        here: set[str] | None,
    ) -> None:
        """Set the states of files behind a filter, which nothing here runs.

        A file in `differing` isn't what git stores. That says nothing about one behind
        a filter, unless git stores a checksum of it. `here` are the objects of a
        partial clone.
        """
        candidates = {
            entry.path: entry
            for entry in entries
            if entry.mode.startswith("100")
            and (entry.path in differing or self._states[entry.path] is GitState.CLEAN)
        }
        filtered = filtered_files(root, self.filters, candidates)
        blobs = {candidates[path].object_id for path in filtered}
        try:
            pointers = pointers_of(root, blobs if here is None else blobs & here)
        except GitError:  # Something is damaged, which a backup reports.
            pointers = {}
        for path in filtered:
            entry = candidates[path]
            pointer = pointers.get(entry.object_id)
            if path in differing and not (
                pointer and has_content_of(root, entry, pointer)
            ):
                self._states[path] = GitState.POSSIBLY_MODIFIED
                continue
            self._states[path] = GitState.FILTERED
            if pointer is not None:
                self._pointers[path] = pointer

    def lfs_object(self, path: str, size: int) -> str | None:
        """The checksum that git has of an unchanged file, if it is one of Git LFS.

        With another size, only the pointer to it is on disk.
        """
        pointer = self._pointers.get(path)
        return pointer.name if pointer and pointer.size == size else None

    def is_converted(self, path: str, size: int) -> bool:
        """Whether a restore would get other bytes than these for an unchanged file."""
        return self._conversions.differs(path, size)

    def state(self, path: str) -> GitState | None:
        """The state of a file that git reports by name."""
        return self._states.get(path)

    def keeps(self, directory: str) -> bool:
        """Whether a directory holds tracked or untracked files."""
        return directory in self._kept_directories

    def holds_clean_files(self, directory: str) -> bool:
        """Whether a directory holds tracked files without changes."""
        return directory in self._directories_with_clean_files

    @cached_property
    def _directories_with_clean_files(self) -> set[str]:
        return _with_parents(
            path for path, state in self._states.items() if state is GitState.CLEAN
        )


def _is_in(path: str, directory: str) -> bool:
    """Whether a path is a directory or something in it. "" is the whole Checkout."""
    return not directory or path == directory or path.startswith(f"{directory}/")


def _with_parents(paths: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for path in paths:
        while path and path not in found:
            found.add(path)
            path = path.rpartition("/")[0]
    return found


@dataclass(frozen=True, slots=True)
class _Directory:
    """A directory to visit, with what its files take over from the ones above it.

    `is_ignored` means that the scan lists it, or one above it, as Ignored, and
    `listed_as` is the path of that one. A name like
    `.git` can be its own or that of a directory above it.
    """

    path: str
    git_state: GitState
    built_in_ignore: str | None = None
    rule: Rule | None = None
    is_ignored: bool = False
    listed_as: str = ""
    has_name_like_git: bool = False

    def child(self, name: str) -> str:
        return f"{self.path}/{name}" if self.path else name


_LOST_GIT = (
    "all files are split by size, because git can't say which are unsaved: this "
    "submodule has lost its `.git`"
)


class _Walk:
    def __init__(
        self,
        scan: CheckoutScan,
        git_view: _GitView | None,
        tracked: set[str],
        rules: Rules,
        leave_out: set[str],
        within: str,
        outer: OuterPlace | None,
    ) -> None:
        self._scan = scan
        self._git = git_view
        # Only known by name, because git can't say more.
        self._tracked = tracked
        self._directories_with_tracked = _with_parents(tracked)
        self._rules = rules
        self._leave_out = leave_out
        self._within = within
        self._root = str(scan.root)
        # Those with a problem for the name of a file or directory in it.
        self._named_like_git = set(self._git.refused if self._git else ())
        # Those listed as Ignored that have something the history doesn't have.
        self._have_ignored_content: set[str] = set()
        # What comes before a path for the Rules.
        self._prefix = f"{outer.path}/" if outer else ""
        self._rule_above = outer.rule if outer else None
        self._in_linked_worktree = scan.worktree is not None or (
            outer is not None and outer.in_linked_worktree
        )

    def run(self, without_git: GitState) -> None:
        # A file that git doesn't mention, such as one created since, is untracked.
        state = without_git if self._git is None else GitState.UNTRACKED
        to_visit = [_Directory("", state, rule=self._rule_above)]
        while to_visit:
            to_visit.extend(self._visit(to_visit.pop()))
        self._scan.ignored = list(self._without_history(self._scan.ignored))
        if self._git is not None:
            self._scan.empty_submodules = sorted(
                filter(self._is_empty, self._git.submodules)
            )

    def _is_empty(self, submodule: str) -> bool:
        rule = self._rules.match(self._prefix + submodule, is_directory=True)
        if rule is not None and rule.layer is None:
            return False
        try:
            return not os.listdir(self._absolute(submodule))
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            return False

    def _absolute(self, path: str) -> str:
        return os.path.join(self._root, path)

    def _visit(self, directory: _Directory) -> list[_Directory]:
        """Record a directory's files, and return its subdirectories to visit."""
        was_ignored = directory.is_ignored
        directory = self._look_up(directory)
        if directory.is_ignored and (not was_ignored or directory.path == self._within):
            directory = self._ignore(directory)
        lists_files = self._lists_files(directory)
        if not lists_files and directory.rule is not None:
            self._have_ignored_content.add(directory.listed_as)
            if is_repo(Path(self._absolute(directory.path))):
                self._scan.left_out.append(directory.path)
            return []

        try:
            with os.scandir(self._absolute(directory.path)) as found:
                entries = list(found)
        except FileNotFoundError:
            return []
        except OSError as exc:
            if lists_files:
                self._unreadable(f"{directory.path}/", exc)
            return []

        if directory.path:
            names = {entry.name for entry in entries}
            is_bare = self._is_bare_repository(directory.path, names)
            if is_bare or ".git" in names:
                if not self._add_nested(directory, is_bare=is_bare):
                    return []
                directory = replace(
                    directory, git_state=GitState.NESTED, built_in_ignore=None
                )
            elif not directory.is_ignored:
                directory = self._look_inside(directory, is_empty=not entries)
                if directory.is_ignored:
                    directory = self._ignore(directory)
                    lists_files = self._lists_files(directory)

        subdirectories: list[_Directory] = []
        for entry in entries:
            if entry.name == ".git" and (directory.path or self._scan.is_repository):
                continue
            path = directory.child(entry.name)
            if not (_is_in(path, self._within) or _is_in(self._within, path)):
                continue
            if entry.is_dir(follow_symlinks=False):
                if path not in self._leave_out:
                    is_like_git = directory.has_name_like_git or is_git_name(entry.name)
                    subdirectories.append(
                        replace(directory, path=path, has_name_like_git=is_like_git)
                    )
            elif lists_files:
                self._add_file(entry, path, directory)
        return subdirectories

    def _lists_files(self, directory: _Directory) -> bool:
        """Whether files are looked at. In a directory with a built-in ignore, a scan
        may look for nothing but other repositories."""
        return not directory.is_ignored or self._may_hold_files_to_list(directory)

    def _is_bare_repository(self, path: str, names: set[str]) -> bool:
        """Files that git tracks belong to the Checkout, whatever they look like."""
        return (
            {"HEAD", "objects", "refs"} <= names
            and ".git" not in names
            and is_git_directory(Path(self._absolute(path)))
            and not self._holds_clean_files(path)
        )

    def _add_nested(self, directory: _Directory, *, is_bare: bool) -> bool:
        """Record another repository. Returns whether to go on with its files here. That
        is so if a Rule leaves it out, but another one may keep some of them."""
        path = directory.path
        if directory.is_ignored and directory.rule is not None:
            self._scan.left_out.append(path)
            self._have_ignored_content.add(directory.listed_as)
            return True
        if directory.is_ignored and is_bare:
            message = (
                "a bare repository in an Ignored directory, which isn't saved, because "
                "tools keep such repositories as a cache"
            )
            self._scan.notes.append(Notice(IGNORED_REPOSITORY, path, message))
        else:
            self._scan.nested.append(NestedPlace(path, directory.rule, is_bare))
            self._check_name(path)
        return False

    def _look_up(self, directory: _Directory) -> _Directory:
        """Apply what git and the Rules say about a directory by its path."""
        if not directory.path:
            return directory  # A pattern can't match the Checkout itself.
        if self._git and directory.path in self._git.gitignored_directories:
            directory = replace(directory, git_state=GitState.GITIGNORED)
        rule = self._rules.match_entry(
            self._prefix + directory.path, is_directory=True, above=directory.rule
        )
        if rule is directory.rule:
            return directory
        return replace(directory, rule=rule, is_ignored=rule.layer is None)

    def _may_hold_files_to_list(self, ignored: _Directory) -> bool:
        """Whether an Ignored directory may hold files that the result lists."""
        if ignored.path != self._within and _is_in(self._within, ignored.path):
            return True
        if ignored.rule and self._holds_clean_files(ignored.path):
            return True
        return self._rules.may_include_below(self._prefix + ignored.path, ignored.rule)

    def _look_inside(self, directory: _Directory, *, is_empty: bool) -> _Directory:
        path = directory.path
        if self._git is not None and path in self._git.submodules:
            if not is_empty:
                self._scan.problems.append(Notice(GIT_FAILED, path, _LOST_GIT))
            # The name of the directory says nothing about the files.
            return replace(directory, git_state=GitState.NO_GIT, built_in_ignore=None)
        ignored_by = directory.built_in_ignore or ignored_directory(
            self._absolute(path)
        )
        is_ignored = (
            ignored_by is not None
            and directory.rule is None
            and not (self._git and self._git.keeps(path))
            and path not in self._directories_with_tracked
        )
        return replace(directory, built_in_ignore=ignored_by, is_ignored=is_ignored)

    def _add_file(
        self, entry: os.DirEntry[str], path: str, directory: _Directory
    ) -> None:
        state = self._git.state(path) if self._git else None
        rule = self._rules.match_entry(
            self._prefix + path, is_directory=False, above=directory.rule
        )
        if (
            directory.is_ignored
            and path != self._within
            and state is not GitState.CLEAN
            and (rule is None or rule.layer is None)
        ):
            self._have_ignored_content.add(directory.listed_as)
            return  # The entry for the directory covers it.
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError as exc:
            self._unreadable(path, exc)
            return

        is_regular = stat.S_ISREG(info.st_mode)
        if (
            state is GitState.CLEAN
            and self._git.is_converted(path, info.st_size)
            # With `never`, the history has to do. It has the content in some form.
            and (rule is None or rule.layer is not None)
        ):
            state = GitState.CONVERTED
        built_in_ignore = directory.built_in_ignore or ignored_file(entry.name)
        facts = FileFacts(
            git_state=state or directory.git_state,
            size=info.st_size,
            built_in_ignore=None if path in self._tracked else built_in_ignore,
            in_linked_worktree=self._in_linked_worktree,
            rule=rule,
        )
        if is_regular and depends_on_text(facts):
            facts = replace(facts, is_text=_is_text(entry.path))
        assignment = assign(facts)
        if assignment.layer is None:
            self._scan.ignored.append(IgnoredPath(path, assignment))
            return
        if not is_regular and not stat.S_ISLNK(info.st_mode):
            self._scan.notes.append(
                Notice(
                    SPECIAL_FILE, path, "a socket, pipe or device, which isn't saved"
                )
            )
            return
        if directory.has_name_like_git or is_git_name(entry.name):
            self._check_name(path)
        lfs_object = self._git.lfs_object(path, info.st_size) if self._git else None
        self._scan.files.append(
            ScannedFile(
                path, facts, assignment, info.st_mtime_ns, info.st_mode, lfs_object
            )
        )
        if (
            is_regular
            and assignment.layer != HISTORY.name
            and not os.access(entry.path, os.R_OK)
        ):
            self._unreadable(path)

    def _check_name(self, path: str) -> None:
        """Add a problem for the first name like `.git` in a path, if it has one."""
        place = git_name_in(path)
        if place is not None and not {path, place} & self._named_like_git:
            self._named_like_git.add(place)
            self._scan.problems.append(_name_like_git(place))

    def _ignore(self, directory: _Directory) -> _Directory:
        if directory.rule is not None:
            assignment = assign_by_rule(directory.rule)
        else:
            assignment = built_in_assignment(directory.built_in_ignore)
        self._scan.ignored.append(IgnoredPath(f"{directory.path}/", assignment))
        return replace(directory, listed_as=directory.path)

    def _without_history(self, ignored: list[IgnoredPath]) -> Iterator[IgnoredPath]:
        """Leave out directories of which the history has everything. A Rule can say
        `never` about them, but that has no effect."""
        for item in ignored:
            path = item.path.removesuffix("/")
            has_history = path != item.path and self._holds_clean_files(path)
            if not has_history or path in {self._within, *self._have_ignored_content}:
                yield replace(item, has_history=has_history)

    def _holds_clean_files(self, directory: str) -> bool:
        return self._git is not None and self._git.holds_clean_files(directory)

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
