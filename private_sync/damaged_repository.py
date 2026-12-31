"""Make a repository from the copy of a git directory that git couldn't use.

The copy may come from anyone. A new repository gets what git reads as mere data: the
objects, refs, reflogs, staged content, and the state of an operation in progress. So it
does the objects of Git LFS and the keys of git-crypt. Refs
to objects that are missing are left out, because git would fail on them. Settings and
hooks are treated like those of any other Archive. All the rest is set aside, as it may
name programs or lead to other places. That includes every symlink: nothing in the copy
is reached through one, because all of them are taken out before anything is read.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.bare_repositories import HEAD, NOT_HEAD
from private_sync.git_crypt import move_keys
from private_sync.git_history import GitRecord, Head, Stash, packed_refs, read_refs
from private_sync.git_names import is_ref_name
from private_sync.git_settings import read_settings, without_secrets
from private_sync.git_status import (
    GitError,
    all_objects,
    create_bare_repository,
    index_entries,
    run_git,
)
from private_sync.lfs_objects import move_lfs_objects
from private_sync.object_files import OBJECTS, PACKED_REFS, SHALLOW, is_object_file
from private_sync.paths import display_path, name_some
from private_sync.saved_state import (
    ATTRIBUTES,
    CONFIG,
    DOT_GIT,
    EXCLUDE,
    HOOKS,
    LFS_OBJECTS,
    SPARSE_CHECKOUT,
    STATE,
    STATE_DIRECTORIES,
    STATE_FILES,
    WORKTREE_CONFIG,
    checkout_directory,
)
from private_sync.state_restorer import SetAside, restore_settings

_REFS = "refs"
_LOGS = "logs"
_INDEX = "index"
_OBJECT_ID = r"[0-9a-f]{40}|[0-9a-f]{64}"
_STASH = "refs/stash"
_STASH_ENTRY = (
    rf"(?:{_OBJECT_ID}) (?P<commit>{_OBJECT_ID}) (?P<name>[^<>]*) <(?P<email>[^<>]*)> "
    r"(?P<date>\d{1,12} [+-]\d{4})(?:\t(?P<message>.*))?"
)


@dataclass
class DamagedRepository:
    """A repository made from what git could use. `directory` is None if the copy has
    only a `.git` that leads nowhere.

    `heads` is by git's name for the worktree, with None for the main checkout. `files`
    has the state files of each Checkout, laid out as `saved_state` describes, and
    `leftovers` is what isn't in the repository. `symlinks` are those that were in the
    copy, with their targets, by the path in it.
    """

    directory: Path | None
    record: GitRecord
    leftovers: Path
    files: Path
    set_aside: SetAside = field(default_factory=SetAside)
    heads: dict[str | None, Head] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    symlinks: dict[str, str] = field(default_factory=dict)


def object_format(git_directory: Path) -> str:
    """The object format in a config, which git may not be able to read."""
    try:
        config = (git_directory / CONFIG).read_bytes()
    except OSError:
        return "sha1"
    is_new = re.search(rb"^\s*objectformat\s*=\s*\"?sha256\b", config, re.I | re.M)
    return "sha256" if is_new else "sha1"


def rebuild_damaged(
    copy: Path, files: Path, directory: Path, worktrees: Iterable[str]
) -> DamagedRepository:
    """Make a new bare repository from a copy, whose files are moved there.

    `files` is a new directory for what `state_restorer` needs, and `worktrees` are the
    names of those to restore. Raises GitError or OSError.
    """
    # Nothing of a nested repository is unpacked if its git directory had no files.
    files.mkdir(parents=True)
    only_dot_git = os.path.lexists(copy / DOT_GIT)
    symlinks = _take_symlinks_out(copy)
    unknown = Head("refs/heads/main", None)
    record = GitRecord(object_format(copy), {}, {}, unknown)
    result = DamagedRepository(directory, record, copy, files, symlinks=symlinks)
    if only_dot_git:
        result.directory = None
        return result
    create_bare_repository(directory, record.object_format)
    for name in _files_below(copy / OBJECTS):
        if is_object_file(name):
            _move(copy / OBJECTS / name, directory / OBJECTS / name)
    _restore_shallow(copy, directory)
    objects = all_objects(directory, isolated=True)
    _restore_refs(result, objects)
    _restore_settings(result)
    move_lfs_objects(copy / LFS_OBJECTS, directory)
    move_keys(copy, directory)
    for worktree in (None, *worktrees):
        place = copy if worktree is None else copy / "worktrees" / worktree
        head = _read_head(place, record, objects)
        if head is None:
            who = (
                "" if worktree is None else f" of the worktree {display_path(worktree)}"
            )
            result.problems.append(f"git's record of what was checked out{who} is lost")
        result.heads[worktree] = head or unknown
        _collect_state(place, files / checkout_directory(worktree))
        if worktree is not None:
            move_keys(place, files / checkout_directory(worktree))
    record.head = result.heads[None]
    record.worktree_heads = {
        name: head for name, head in result.heads.items() if name is not None
    }
    head = record.head
    value = f"ref: {head.branch}" if head.branch else head.commit
    (directory / HEAD).write_text(f"{value}\n", errors="surrogateescape")
    return result


def _take_symlinks_out(copy: Path) -> dict[str, str]:
    """Remove every symlink from a copy, and return the targets by path in it.

    Those among the hooks stay, because hooks are only ever moved as a whole.
    """
    found = {}
    for dirpath, dirnames, filenames in os.walk(copy):
        for name in (*dirnames, *filenames):
            place = os.path.join(dirpath, name)
            path = os.path.relpath(place, copy)
            if os.path.islink(place) and path != HOOKS:
                found[path] = os.readlink(place)
                os.unlink(place)
        if Path(dirpath) == copy:
            dirnames[:] = [name for name in dirnames if name != HOOKS]
    return found


def _files_below(directory: Path) -> list[str]:
    """The relative paths of all files in a directory of a copy.

    Call it only after `_take_symlinks_out`: it would leave out a symlink to a
    directory, but list one to a file.
    """
    return sorted(
        os.path.relpath(os.path.join(dirpath, name), directory)
        for dirpath, _, filenames in os.walk(directory)
        for name in filenames
    )


def _move(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)


def _plain(file: Path) -> bytes | None:
    """The content of a file, or None if there is none or it is something else."""
    return file.read_bytes() if file.is_file() else None


def _restore_shallow(copy: Path, directory: Path) -> None:
    content = _plain(copy / SHALLOW)
    if content and re.fullmatch(rf"(?:(?:{_OBJECT_ID})\n)+".encode(), content):
        _move(copy / SHALLOW, directory / SHALLOW)


def _restore_refs(result: DamagedRepository, objects: set[str]) -> None:
    copy, directory, record = result.leftovers, result.directory, result.record
    assert directory is not None
    found: dict[str, str] = {}
    packed = os.fsdecode(_plain(copy / PACKED_REFS) or b"")
    for line in packed.split("\n"):
        object_id, _, name = line.partition(" ")
        if name and not line.startswith("#"):
            found[name] = object_id
    # These are newer than what is in the file above.
    for path in _files_below(copy / _REFS):
        content = os.fsdecode(_plain(copy / _REFS / path) or b"")
        found[f"{_REFS}/{path}"] = content.rstrip("\n")
    lost = []
    symbolic: dict[str, str] = {}
    for name, value in sorted(found.items()):
        target = value.removeprefix("ref: ")
        above = name.split("/")
        is_below = any("/".join(above[:i]) in found for i in range(1, len(above)))
        if not is_ref_name(name) or is_below:
            lost.append(name)
        elif value in objects:
            record.refs[name] = value
        elif target != value and is_ref_name(target):
            symbolic[name] = target
        else:
            lost.append(name)
    (directory / PACKED_REFS).write_bytes(packed_refs(record))
    for name, target in symbolic.items():
        if target in record.refs and name not in record.refs:
            run_git(directory, "symbolic-ref", name, target, isolated=True)
            record.symbolic_refs[name] = target
    if lost:
        result.problems.append(
            "refs that git couldn't read, or whose objects are missing, aren't "
            f"restored: {name_some(lost)}"
        )
    # The reflogs may show where a lost ref was.
    for name in _files_below(copy / _LOGS):
        if name == HEAD or is_ref_name(name):
            _move(copy / _LOGS / name, directory / _LOGS / name)
    read_refs(directory, isolated=True)  # Makes sure that git accepts them.
    record.stashes = _read_stashes(result, objects)
    if record.stashes:
        record.refs.pop(_STASH, None)


def _read_stashes(result: DamagedRepository, objects: set[str]) -> list[Stash]:
    """The stash list from its reflog. Entries that are damaged, or whose commits are
    missing, are left out, which is a problem."""
    assert result.directory is not None
    content = _plain(result.directory / _LOGS / _STASH) or b""
    lines = list(filter(None, os.fsdecode(content).split("\n")))
    found = []
    for line in reversed(lines):
        match = re.fullmatch(_STASH_ENTRY, line)
        if match is not None and match["commit"] in objects:
            saved_as = f"{_STASH}@{{{len(found)}}}"
            found.append(Stash(saved_as=saved_as, **match.groupdict("")))
    damaged = len(lines) - len(found)
    if damaged:
        result.problems.append(
            "some stashes aren't restored, because their entries in git's list are "
            f"damaged or their commits are missing: {damaged:,} of {len(lines):,}"
        )
    return found


def _restore_settings(result: DamagedRepository) -> None:
    copy, directory, record = result.leftovers, result.directory, result.record
    assert directory is not None
    for name in (CONFIG, EXCLUDE, ATTRIBUTES, HOOKS):
        is_usable = name == HOOKS or _plain(copy / name) is not None
        if name == CONFIG and is_usable:
            is_usable = _is_config(copy / name)
        if is_usable and os.path.lexists(copy / name):
            _move(copy / name, result.files / name)
    config = result.files / CONFIG
    settings = read_settings(config, isolated=True) if config.exists() else []
    for setting in without_secrets(settings)[0]:
        section, name, key = setting.parts
        if (section, key) == ("remote", "url") and name and setting.value:
            record.remotes.setdefault(name, setting.value)
    result.set_aside, problems = restore_settings(result.files, record, directory)
    result.problems += problems


def _is_config(file: Path) -> bool:
    try:
        read_settings(file, isolated=True)
    except GitError:
        return False
    return True


def _read_head(place: Path, record: GitRecord, objects: set[str]) -> Head | None:
    value = os.fsdecode(_plain(place / HEAD) or b"").rstrip("\n")
    if value in objects:
        return Head(None, value)
    branch = value.removeprefix("ref: ")
    is_branch = branch != value and is_ref_name(branch)
    return Head(branch, record.refs.get(branch)) if is_branch else None


def _collect_state(place: Path, files: Path) -> None:
    """Lay out the state files of a Checkout like those in any other Archive."""
    names = [name for name in STATE_FILES if _plain(place / name) is not None]
    for directory in STATE_DIRECTORIES:
        inside = _files_below(place / directory)
        names += [f"{directory}/{name}" for name in inside if "/" not in name]
    for name in names:
        _move(place / name, files / STATE / name)
    if _plain(place / "info/sparse-checkout") is not None:
        _move(place / "info/sparse-checkout", files / SPARSE_CHECKOUT)
    if _plain(place / WORKTREE_CONFIG) is not None and _is_config(
        place / WORKTREE_CONFIG
    ):
        _move(place / WORKTREE_CONFIG, files / WORKTREE_CONFIG)


def restore_index(
    damaged: DamagedRepository, worktree: str | None, git_directory: Path
) -> str | None:
    """Write the index of a Checkout anew, and return the problem if git can't read it.

    git checks the paths only when they are added to an index, so the one in the copy
    can't be used as it is.
    """
    place = damaged.leftovers
    if worktree is not None:
        place = place / "worktrees" / worktree
    if _plain(place / _INDEX) is None:
        return None
    index = git_directory / _INDEX
    shared = [path for path in place.glob("sharedindex.*") if _plain(path) is not None]
    try:
        for path in shared:
            shutil.copyfile(path, git_directory / path.name)
        shutil.copyfile(place / _INDEX, index)
        entries = index_entries(git_directory, isolated=True)
        index.unlink()
        lines = [
            f"{entry.mode} {entry.object_id} {entry.stage}\t{entry.path}\0"
            for entry in entries
        ]
        _update_index(git_directory, "--index-info", lines)
        for option, attribute in (
            ("--skip-worktree", "skip_worktree"),
            ("--assume-unchanged", "assume_unchanged"),
        ):
            paths = [f"{it.path}\0" for it in entries if getattr(it, attribute)]
            _update_index(git_directory, option, paths)
        (place / _INDEX).unlink()
    except GitError as exc:
        index.unlink(missing_ok=True)
        return f"staged content isn't restored: {exc}"
    finally:
        for path in shared:
            (git_directory / path.name).unlink()
    return None


def _update_index(directory: Path, option: str, items: list[str]) -> None:
    if not items:
        return
    words = [option] if option == "--index-info" else [option, "--stdin"]
    content = os.fsencode("".join(items))
    run_git(directory, "update-index", "-z", *words, stdin=content, isolated=True)


def set_leftovers_aside(damaged: DamagedRepository, directory: Path) -> bool:
    """Move the rest of the copy to a new path. False if there is nothing in it.

    git must not take it, or the git directory of a submodule in it, for a repository.
    """
    for name, target in damaged.symlinks.items():
        place = damaged.leftovers / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.symlink_to(target)
    is_empty = True
    for dirpath, dirnames, filenames in os.walk(damaged.leftovers, topdown=False):
        if HEAD in (*dirnames, *filenames):
            os.replace(os.path.join(dirpath, HEAD), os.path.join(dirpath, NOT_HEAD))
        if any(os.scandir(dirpath)):
            is_empty = False
        elif Path(dirpath) != damaged.leftovers:
            os.rmdir(dirpath)
    if not is_empty:
        os.replace(damaged.leftovers, directory)
    return not is_empty
