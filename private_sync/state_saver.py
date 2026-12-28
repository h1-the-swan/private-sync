"""Collect what git knows beside the history: stashes, staged content, operations in
progress, config and hooks."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from private_sync.checkout import CheckoutScan, Notice
from private_sync.file_modes import modes_document, umask_of, usual_mode
from private_sync.git_history import (
    INDEX,
    ExtraRef,
    GitRecord,
    Head,
    read_stashes,
)
from private_sync.git_names import is_git_name
from private_sync.git_settings import (
    Setting,
    read_settings,
    without_secrets,
    write_settings,
)
from private_sync.git_status import (
    GITLINK,
    GitError,
    IndexEntry,
    index_entries,
    run_git,
    without_filters,
)
from private_sync.layers import HISTORY, GitState
from private_sync.object_lookup import OBJECT_IDS, GitObject, look_up
from private_sync.paths import display_path
from private_sync.plan import NestedPlan, Plan
from private_sync.saved_state import (
    ASSUME_UNCHANGED,
    ATTRIBUTES,
    CONFIG,
    EXCLUDE,
    FILTERED,
    GIT_STATE,
    HOOKS,
    INDEX_CHANGES,
    INTENT_TO_ADD,
    MODES,
    NOT_ON_DISK,
    REFS_OF_CHECKOUT,
    SKIP_WORKTREE,
    SPARSE_CHECKOUT,
    STATE,
    STATE_DIRECTORIES,
    STATE_FILES,
    STATUS,
    TODO_LISTS,
    WORKTREE_CONFIG,
    checkout_directory,
)

# Not a real mode. git takes it to mean that the path isn't in the index.
_REMOVED = "0"
_STORED_DIFFERENTLY = (GitState.FILTERED, GitState.CONVERTED)
_SHORT_ID = re.compile(rb"[0-9a-f]{4,64}")


def save_git_state(
    plan: Plan, record: GitRecord, repository: Path, written: Path, directory: Path
) -> None:
    """Write files with the git state of a Project into `directory`, as `saved_state`
    describes them, and add what they need from the history to the record.

    `repository` and `written` are those of `create_borrowing_repository`. What can't be
    saved of a single part is a problem in the plan. Raises GitError if the stashes
    can't be read.
    """
    saver = _StateSaver(plan, record, repository, written, directory)
    record.stashes = read_stashes(saver.git_directory, record.extra)
    saver.run()


class _StateSaver:
    def __init__(
        self,
        plan: Plan,
        record: GitRecord,
        repository: Path,
        written: Path,
        directory: Path,
    ) -> None:
        assert plan.project.git_directory is not None
        self.git_directory = plan.project.git_directory
        self._plan = plan
        self.record = record
        self._repository = repository
        self._written = written
        self.directory = directory
        self._number = 0
        self._has_worktree_config = False
        self._secrets: set[str] = set()

    def run(self) -> None:
        source = self.git_directory
        self._try("git's config", self._save_config, source / "config", CONFIG)
        self._try("info/exclude", self._copy, source / EXCLUDE, EXCLUDE)
        self._try("info/attributes", self._copy, source / ATTRIBUTES, ATTRIBUTES)
        self._save_hooks(source / HOOKS)

        scans = self._plan.checkouts_by_name
        if not self._plan.project.is_bare:
            self._save_checkout(None, self.record.head, source, scans.get(None))
        for name, head in sorted(self.record.worktree_heads.items()):
            directory = source / checkout_directory(name)
            self._save_checkout(name, head, directory, scans.get(name))
        self.record.without_secrets = sorted(self._secrets)

    def _try(self, what: str, save: Callable[..., None], *args: object) -> None:
        try:
            save(*args)
        except (GitError, OSError) as exc:
            self._problem(what, str(exc))

    def _problem(self, what: str, reason: str) -> None:
        message = f"{what} isn't saved: {reason}"
        self._plan.problems.append(Notice(GIT_STATE, "", message))

    def _new(self, name: str) -> Path:
        path = self.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _copy(self, source: Path, name: str) -> None:
        """Copy a file if it exists. The copy is what is saved and looked at."""
        if source.is_file():
            shutil.copy2(source, self._new(name))

    def _save_config(self, source: Path, name: str) -> None:
        if not source.is_file():
            return
        settings, changed = without_secrets(read_settings(source))
        if isinstance(self._plan, NestedPlan):
            # It leads from the git directory of a submodule to where that was.
            settings = [it for it in settings if it.key != "core.worktree"]
        write_settings(self._new(name), settings)
        self._secrets.update(changed)
        if name == CONFIG:
            self._has_worktree_config = any(
                setting.key == "extensions.worktreeconfig" and _is_true(setting)
                for setting in settings
            )

    def _save_hooks(self, source: Path) -> None:
        if source.is_symlink():
            self._new(HOOKS).symlink_to(os.readlink(source))
            return
        to_visit = [(source, HOOKS)]
        while to_visit:
            directory, name = to_visit.pop()
            try:
                entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
            except FileNotFoundError:
                continue
            except OSError as exc:
                self._problem(name, str(exc.strerror))
                continue
            for entry in entries:
                path = f"{name}/{entry.name}"
                if is_git_name(entry.name):
                    self._problem(path, "it is the git data of another repository")
                elif entry.is_dir(follow_symlinks=False):
                    to_visit.append((Path(entry.path), path))
                elif name != HOOKS or not entry.name.endswith(".sample"):
                    self._try(display_path(path), self._save_hook, entry, path)

    def _save_hook(self, entry: os.DirEntry[str], name: str) -> None:
        if entry.is_symlink() or entry.is_file():
            shutil.copy2(entry.path, self._new(name), follow_symlinks=False)

    def _save_checkout(
        self, worktree: str | None, head: Head, source: Path, scan: CheckoutScan | None
    ) -> None:
        """Save the state of one Checkout. `scan` is None if its files aren't saved."""
        what = "the main checkout"
        directory = checkout_directory(worktree)
        if worktree is not None:
            what = f"worktree {display_path(worktree)}"
        saver = _CheckoutSaver(self, worktree, head, source, scan, directory)
        self._try(f"staged content of {what}", saver.save_index)
        self._try(f"an operation in progress in {what}", saver.save_state)
        self._try(
            f"the sparse checkout of {what}",
            self._copy, source / "info/sparse-checkout",
            f"{directory}/{SPARSE_CHECKOUT}",
        )  # fmt: skip
        if self._has_worktree_config:
            self._try(
                f"git's config for {what}",
                self._save_config, source / "config.worktree",
                f"{directory}/{WORKTREE_CONFIG}",
            )  # fmt: skip

    def add_ref(
        self, worktree: str | None, object_id: str, stands_for: str | None = None
    ) -> None:
        self._number += 1
        saved_as = f"{self.record.extra}/state/{self._number}"
        refs = self.record.checkout_refs.setdefault(worktree, [])
        refs.append(ExtraRef(saved_as, object_id, stands_for))

    def in_repository(self, *args: str, stdin: bytes = b"") -> str:
        """Run git where the objects of the Project are."""
        return run_git(self._repository, "--no-replace-objects", *args, stdin=stdin)

    def look_up(self, names: Iterable[str]) -> list[GitObject | None]:
        return look_up(self._repository, names, follow_replacements=False)

    def write_object(self, *args: str, stdin: bytes = b"") -> str:
        """Run git where new objects can be written, and those of the Project aren't."""
        # The Project may have files with names that git usually refuses.
        settings = {"core.protectHFS": "false", "core.protectNTFS": "false"}
        return run_git(self._written, *args, stdin=stdin, settings=settings)

    def write(self, name: str, content: bytes) -> None:
        self._new(name).write_bytes(content)

    def copy(self, source: Path, name: str) -> None:
        self._copy(source, name)


class _CheckoutSaver:
    def __init__(
        self,
        saver: _StateSaver,
        worktree: str | None,
        head: Head,
        source: Path,
        scan: CheckoutScan | None,
        directory: str,
    ) -> None:
        self._saver = saver
        self._worktree = worktree
        self._head = head
        self._source = source
        self._scan = scan
        self._directory = directory

    def save_index(self) -> None:
        entries = index_entries(self._source)
        intended = self._intended(entries)
        changes = _changes(self._committed(), entries, len(self._empty_id()))
        if changes:
            tree = self._staged_tree(entries, changes, intended)
            if tree is not None:
                self._saver.add_ref(self._worktree, tree, INDEX)
            self._write(INDEX_CHANGES, map(_index_line, changes))
        self._write(INTENT_TO_ADD, sorted(intended))
        self._write(
            SKIP_WORKTREE, (entry.path for entry in entries if entry.skip_worktree)
        )
        self._write(
            ASSUME_UNCHANGED,
            (entry.path for entry in entries if entry.assume_unchanged),
        )
        if self._scan is None:
            return
        modes = {entry.path: entry.mode for entry in entries}
        self._write(
            FILTERED,
            (
                file.path
                for file in self._scan.files
                if file.facts.git_state in _STORED_DIFFERENTLY
                # The others belong to nested repositories.
                and file.path in modes
            ),
        )
        self._save_modes(self._scan, modes)
        saved = {file.path for file in self._scan.files}
        is_on_disk = _DiskLookup(self._scan.root)
        self._write(
            NOT_ON_DISK,
            (
                path
                for path, mode in modes.items()
                if path not in saved and not is_on_disk(path, mode == GITLINK)
            ),
        )
        if not self._scan.git_failed:
            status = run_git(
                self._scan.root, "status", "--porcelain=v2", "--branch",
                # Finding renames can need objects that only the remote has.
                *(["--no-renames"] if self._saver.record.is_partial else []),
                # A damaged submodule makes `git status` fail.
                "--ignore-submodules=all",
                settings=without_filters(self._scan.filters),
            )  # fmt: skip
            self._saver.write(f"{self._directory}/{STATUS}", os.fsencode(status))

    def _save_modes(self, scan: CheckoutScan, in_index: Mapping[str, str]) -> None:
        """List the modes that a checkout from the history wouldn't restore."""
        umask = umask_of(self._saver.git_directory)
        unusual = {}
        for file in scan.files:
            if file.assignment.layer != HISTORY.name or not stat.S_ISREG(file.mode):
                continue
            in_git = in_index.get(file.path)
            if in_git is not None and stat.S_IMODE(file.mode) != usual_mode(
                umask, is_executable=in_git == "100755"
            ):
                unusual[file.path] = file.mode
        if unusual:
            name = f"{self._directory}/{MODES}"
            self._saver.write(name, modes_document(unusual))

    def _write(self, name: str, items: Iterable[str]) -> None:
        """Write a list, unless it is empty."""
        content = "".join(f"{item}\0" for item in items)
        if content:
            self._saver.write(f"{self._directory}/{name}", os.fsencode(content))

    def _committed(self) -> dict[str, tuple[str, str]]:
        """The mode and object id of each path in HEAD."""
        if self._head.commit is None:
            return {}
        tree = self._saver.in_repository("ls-tree", "-r", "-z", self._head.commit)
        committed = {}
        for record in filter(None, tree.split("\0")):
            details, _, path = record.partition("\t")
            mode, _, object_id = details.split(" ")
            committed[path] = (mode, object_id)
        return committed

    def _empty_id(self, kind: bytes = b"blob") -> str:
        is_sha1 = self._saver.record.object_format == "sha1"
        algorithm = hashlib.sha1 if is_sha1 else hashlib.sha256
        return algorithm(kind + b" 0\0").hexdigest()

    def _intended(self, entries: list[IndexEntry]) -> set[str]:
        """Paths added with `git add --intent-to-add`, which look like empty files."""
        empty = self._empty_id()
        candidates = {
            entry.path
            for entry in entries
            if entry.object_id == empty and not entry.stage
        }
        if not candidates:
            return set()
        # `git diff-index` would write objects to expand the index of a sparse checkout.
        really_staged = run_git(
            self._source,
            "diff", "--no-ext-diff", "--cached", "--name-only", "-z",
            "--no-renames", "--ita-invisible-in-index", self._empty_id(b"tree"),
        )  # fmt: skip
        return candidates.difference(really_staged.split("\0"))

    def _staged_tree(
        self, entries: list[IndexEntry], changes: list[IndexEntry], intended: set[str]
    ) -> str | None:
        """A tree that holds all content of the index, or None if HEAD has it all."""
        added = {
            entry.object_id
            for entry in changes
            if entry.mode not in (_REMOVED, GITLINK) and entry.path not in intended
        }
        is_partial = self._saver.record.is_partial  # The remote has the rest.
        found = self._existing({name.encode() for name in added})
        if len(found) != len(added) and not is_partial:
            raise GitError("the repository lacks some of it")
        run = self._saver.write_object
        if any(entry.stage for entry in entries):
            # There is no tree for an index with conflicts, so this one is just a list.
            lines = "".join(f"100644 blob {name}\t{name}\0" for name in sorted(added))
            tree = run("mktree", "--missing", "-z", stdin=lines.encode())
            return tree.strip() if added else None
        lines = "".join(
            f"{_index_line(entry)}\0" for entry in entries if entry.path not in intended
        )
        run("read-tree", "--empty")
        run("update-index", "-z", "--index-info", stdin=os.fsencode(lines))
        tree = run("write-tree", "--missing-ok").strip()
        committed = self._empty_id(b"tree")
        if self._head.commit is not None:
            name = f"{self._head.commit}^{{tree}}"
            committed = self._saver.in_repository("rev-parse", name).strip()
        return None if tree == committed else tree

    def save_state(self) -> None:
        names = state_files(self._source, is_included=self._scan is not None)
        into = f"{self._directory}/{STATE}"
        wanted: set[bytes] = set()
        for name in names:
            self._saver.copy(self._source / name, f"{into}/{name}")
            copy = self._saver.directory / into / name
            if copy.exists():
                wanted |= object_names(name, copy.read_bytes())
        for object_id in self._existing(wanted):
            self._saver.add_ref(self._worktree, object_id)
        if self._worktree is not None:
            refs = run_git(
                self._source, "for-each-ref", "--format=%(objectname) %(refname)",
                *REFS_OF_CHECKOUT,
            )  # fmt: skip
            for line in filter(None, refs.split("\n")):
                object_id, name = line.split(" ")
                self._saver.add_ref(self._worktree, object_id, name)

    def _existing(self, names: set[bytes]) -> list[str]:
        """The ids of those objects that exist, for ids that may be shortened."""
        found = self._saver.look_up(os.fsdecode(name) for name in sorted(names))
        return sorted({item.name for item in found if item is not None})


def _changes(
    committed: dict[str, tuple[str, str]], entries: list[IndexEntry], id_length: int
) -> list[IndexEntry]:
    """What turns the index of a commit into this one.

    An entry with the mode _REMOVED removes a path. Those come first, because a file can
    be where a directory was.
    """
    index: dict[str, list[IndexEntry]] = {}
    for entry in entries:
        index.setdefault(entry.path, []).append(entry)
    removed, added = [], []
    for path in sorted(committed.keys() | index.keys()):
        found = index.get(path, [])
        values = [(entry.mode, entry.object_id) for entry in found if not entry.stage]
        if len(found) == 1 and values == [committed.get(path)]:
            continue
        if path in committed:
            removed.append(IndexEntry(path, _REMOVED, "0" * id_length))
        added += found
    return removed + added


def _index_line(entry: IndexEntry) -> str:
    if entry.mode == _REMOVED:
        return f"0 {entry.object_id}\t{entry.path}"
    return f"{entry.mode} {entry.object_id} {entry.stage}\t{entry.path}"


def state_files(git_directory: Path, *, is_included: bool) -> list[str]:
    """The names of the files about something in progress that are saved of a Checkout,
    from its own git directory. Some may not exist. `is_included` says whether the
    Checkout's files are saved too."""
    names = list(STATE_FILES)
    if not is_included:
        # This one is there after most commands, also if nothing is in progress.
        names.remove("ORIG_HEAD")
    for directory in STATE_DIRECTORIES:
        if (git_directory / directory).is_dir():
            names += [
                f"{directory}/{entry.name}"
                for entry in sorted(
                    os.scandir(git_directory / directory), key=lambda it: it.name
                )
                # The first is an index, which git makes anew when it needs one.
                if entry.name != "patch-merge-index"
                and not entry.name.endswith((".lock", ".swp"))
                and entry.is_file(follow_symlinks=False)
            ]
    return names


def object_names(name: str, content: bytes) -> set[bytes]:
    """What may be an id of an object in a state file. Todo lists shorten them."""
    names = set(OBJECT_IDS.findall(content))
    if name in TODO_LISTS:
        for line in content.splitlines():
            words = line.split()[:3]
            names.update(word for word in words if _SHORT_ID.fullmatch(word))
    return names


def _is_true(setting: Setting) -> bool:
    return setting.value is None or setting.value.lower() in ("true", "yes", "on", "1")


class _DiskLookup:
    """Tells whether a tracked path is there, as git sees it: a file behind a symlink to
    another directory isn't."""

    def __init__(self, root: Path) -> None:
        self._root = str(root)
        self._directories = {"": True}

    def __call__(self, path: str, is_submodule: bool) -> bool:
        if is_submodule:
            return self._is_directory(path)
        if not self._is_directory(path.rpartition("/")[0]):
            return False
        try:
            mode = os.lstat(os.path.join(self._root, path)).st_mode
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return True
        return stat.S_ISREG(mode) or stat.S_ISLNK(mode)

    def _is_directory(self, path: str) -> bool:
        if path not in self._directories:
            above = self._is_directory(path.rpartition("/")[0])
            try:
                mode = os.lstat(os.path.join(self._root, path)).st_mode if above else 0
            except OSError as exc:
                mode = stat.S_IFDIR if isinstance(exc, PermissionError) else 0
            self._directories[path] = stat.S_ISDIR(mode)
        return self._directories[path]
