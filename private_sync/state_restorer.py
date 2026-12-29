"""Put back what an Archive holds of git beside the history.

The Archive may come from anyone. Only settings that `git_settings.py` knows to be
harmless take effect. The others, and hooks, go into a directory that git doesn't look
at. State files are put back, because an operation in progress needs them, and git uses
them only when the user continues it.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.conversions import CHECKOUT_SETTINGS
from private_sync.file_modes import read_modes, set_mode
from private_sync.git_history import GitRecord, Head, Stash
from private_sync.git_names import is_refused_in_index, is_remote_name
from private_sync.git_settings import (
    Setting,
    SortedSettings,
    is_harmless_url,
    may_name_programs,
    read_settings,
    sort_settings,
    sort_worktree_settings,
    write_settings,
)
from private_sync.git_status import (
    GitError,
    IndexEntry,
    all_objects,
    filter_attributes,
    index_entries,
    run_git,
)
from private_sync.object_lookup import blob_sizes
from private_sync.paths import display_path, name_some, shell_word
from private_sync.saved_state import (
    ASSUME_UNCHANGED,
    ATTRIBUTES,
    CONFIG,
    EXCLUDE,
    FILTERED,
    HOOKS,
    INDEX_CHANGES,
    INTENT_TO_ADD,
    MODES,
    NOT_ON_DISK,
    SKIP_WORKTREE,
    SPARSE_CHECKOUT,
    STATE,
)

# As a git filter, this prints what the index has for a file.
STORED_CONTENT = "git cat-file blob :%f"
# With this, git compares a file as if it had LF in place of each CR LF.
_ANY_LINE_ENDING = {"core.autocrlf": "input"}

HOW_TO_TURN_ON = "HOW-TO-TURN-ON.txt"
# Has the rest of a git directory that git couldn't use.
LEFTOVERS = "git-directory"


@dataclass
class SetAside:
    """What isn't in effect in a restored repository, because it can run programs.

    `settings` are those for the whole repository. `worktree_settings` maps the git
    directory of a Checkout to its own, with the name of the file that has them.
    `leftovers` is a directory with the rest of a git directory that git couldn't use.
    """

    settings: list[Setting] = field(default_factory=list)
    worktree_settings: dict[Path, tuple[str, list[Setting]]] = field(
        default_factory=dict
    )
    hooks: list[str] = field(default_factory=list)
    has_attributes: bool = False
    leftovers: Path | None = None
    directory: Path | None = None
    commands: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(
            self.settings
            or self.worktree_settings
            or self.hooks
            or self.has_attributes
            or self.leftovers
        )


# The repository as a whole.


def restore_settings(
    files: Path, record: GitRecord, directory: Path
) -> tuple[SetAside, list[str]]:
    """Apply what is harmless of the config and of `info/` in an Archive.

    `files` is the directory `git/` of the unpacked Archive, and `directory` the new
    repository. Also returns the problems. Raises GitError.
    """
    config = files / CONFIG
    settings = read_settings(config, isolated=True) if config.exists() else []
    found = sort_settings(settings)
    problems = _restore_remotes(found, record, directory)
    if found.harmless:
        write_settings(directory / "config", found.harmless)
    set_aside = SetAside(settings=found.others)
    (directory / "info").mkdir(exist_ok=True)
    if (files / EXCLUDE).exists():
        shutil.copyfile(files / EXCLUDE, directory / EXCLUDE)
    if (files / ATTRIBUTES).exists():
        if may_name_programs((files / ATTRIBUTES).read_bytes()):
            set_aside.has_attributes = True
        else:
            shutil.copyfile(files / ATTRIBUTES, directory / ATTRIBUTES)
    set_aside.hooks = sorted(_hooks(files))
    return set_aside, problems


def _restore_remotes(
    found: SortedSettings, record: GitRecord, directory: Path
) -> list[str]:
    """Let git check the name of each remote. One it refuses loses its settings here."""
    problems = []
    refused = {
        setting.parts[1]
        for setting in found.others
        if setting.parts[0] == "remote" and setting.parts[2].endswith("url")
    }
    for name, url in sorted(record.remotes.items()):
        if name in refused:
            continue
        own = [item for item in found.harmless if item.parts[:2] == ("remote", name)]
        try:
            if not is_remote_name(name):
                raise GitError("git doesn't allow its name")
            if not is_harmless_url(url):
                raise GitError("its URL isn't of a kind that git handles by itself")
            run_git(directory, "remote", "add", "--", name, url, isolated=True)
            if own:  # They take the place of what this has set.
                section = f"remote.{name}"
                run_git(directory, "config", "--remove-section", section, isolated=True)
        except GitError as exc:
            what = f"the remote {display_path(name)} isn't set up"
            problems.append(f"{what}: {exc}")
            found.harmless = [item for item in found.harmless if item not in own]
            found.others += own
    return problems


def _hooks(files: Path) -> Iterator[str]:
    root = files / HOOKS
    if root.is_symlink():
        yield f"a symlink to {os.readlink(root)}"
        return
    for dirpath, dirnames, filenames in os.walk(root):
        links = [name for name in dirnames if os.path.islink(f"{dirpath}/{name}")]
        for name in (*links, *filenames):
            yield os.path.relpath(f"{dirpath}/{name}", root)


def restore_stashes(directory: Path, stashes: list[Stash]) -> None:
    """Make the stash list of a new repository. Raises GitError."""
    if not stashes:
        return
    run_git(directory, "update-ref", "refs/stash", stashes[0].commit, isolated=True)
    lines = []
    before = "0" * len(stashes[0].commit)
    for stash in reversed(stashes):
        who = f"{stash.name} <{stash.email}> {stash.date}"
        lines.append(f"{before} {stash.commit} {who}\t{stash.message}\n")
        before = stash.commit
    # git would drop an entry for the same commit as the one before.
    log = directory / "logs" / "refs" / "stash"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(os.fsencode("".join(lines)))


# A single Checkout. `files` is its directory in `git/` of the unpacked Archive, which
# doesn't exist if nothing could be saved.


class TreeMissing(GitError):
    """A partial clone lacks the list of files of the commit that is checked out."""


@dataclass(frozen=True)
class LoadedIndex:
    """The entries of a restored index. `missing` are the paths whose content isn't
    there, which is possible only in a partial clone. `refused` are paths that aren't in
    it, because git takes a name in them for `.git`. `modes` are those of files that
    don't have the usual one."""

    entries: list[IndexEntry]
    missing: set[str]
    refused: list[str]
    modes: dict[str, int]


def load_index(
    directory: Path, head: Head, files: Path, *, is_partial: bool = False
) -> LoadedIndex:
    """Fill the index of a Checkout, or of a bare repository to try it out.

    Raises TreeMissing, or GitError if git refuses the index, or if content is missing
    from the history of a complete repository, one without `is_partial`.
    """
    try:
        refused = _read_tree(directory, head.commit)
    except GitError as exc:
        if not is_partial:
            raise
        raise TreeMissing(
            f"only the remote has the list of files of commit {head.commit}, because "
            "this is a partial clone. `git reset` gets it"
        ) from exc
    changes = []
    for record in filter(None, os.fsdecode(_read(files / INDEX_CHANGES)).split("\0")):
        path = record.partition("\t")[2]
        if not is_refused_in_index(path):
            changes.append(record)
        elif record.startswith("0 "):
            refused.discard(path)
        else:
            refused.add(path)
    entries = _add_to_index(directory, changes)
    listed = {
        path
        for name in (INTENT_TO_ADD, SKIP_WORKTREE, ASSUME_UNCHANGED, NOT_ON_DISK)
        for path in _paths(files / name)
    }
    try:
        modes = read_modes(_read(files / MODES))
    except ValueError as exc:
        raise GitError(f"the list of modes in the Archive is damaged: {exc}") from exc
    modes = {it: mode for it, mode in modes.items() if not is_refused_in_index(it)}
    listed |= modes.keys()
    if not listed <= {entry.path for entry in entries}:
        raise GitError("the lists of staged files in the Archive don't agree")
    intended = set(_paths(files / INTENT_TO_ADD))
    blobs = {
        entry.object_id
        for entry in entries
        if not entry.is_submodule and entry.path not in intended
    }
    if is_partial:
        missing = blobs - all_objects(directory, isolated=True)
    else:
        missing = blobs - blob_sizes(directory, blobs, isolated=True).keys()
    if missing and not is_partial:
        raise GitError("the history lacks some of the staged content")
    paths = {entry.path for entry in entries if entry.object_id in missing}
    return LoadedIndex(entries, paths, sorted(refused), modes)


def _read_tree(directory: Path, commit: str | None) -> set[str]:
    """Fill the index with the files of a commit, and return the paths git refuses."""
    try:
        run_git(directory, "read-tree", commit or "--empty", isolated=True)
        return set()
    except GitError:
        if commit is None:
            raise
        options = ("ls-tree", "-r", "-z", "--full-tree")
        tree = run_git(directory, *options, commit, isolated=True).split("\0")
        refused = {
            path
            for record in filter(None, tree)
            if is_refused_in_index(path := record.partition("\t")[2])
        }
        if not refused:
            raise
    run_git(directory, "read-tree", "--empty", isolated=True)
    lines = []
    for record in filter(None, tree):
        details, _, path = record.partition("\t")
        if path not in refused:
            mode, _, object_id = details.split(" ")
            lines.append(f"{mode} {object_id} 0\t{path}")
    _add_to_index(directory, lines)
    return refused


def _add_to_index(directory: Path, changes: list[str]) -> list[IndexEntry]:
    """Change the index with lines for `git update-index --index-info`, and return all
    that is in it then. Raises GitError if git refuses a path."""
    content = os.fsencode("".join(f"{change}\0" for change in changes))
    if content:
        run_git(
            directory, "update-index", "-z", "--index-info", stdin=content,
            isolated=True,
        )  # fmt: skip
    entries = index_entries(directory, isolated=True)
    # git skips a path that it doesn't allow, such as one in `.git`, without an error.
    staged = {(it.mode, it.object_id, it.stage, it.path) for it in entries}
    if any(change not in staged for change in staged_entries(content)):
        raise GitError("git refuses some of the staged files")
    return entries


def refused_files(paths: list[str]) -> str:
    """The problem with paths that a restored index doesn't have."""
    return (
        "files that git had and that aren't restored, because it takes a name in their "
        f"path for `.git`: {name_some(paths)}. They are in the history, and the next "
        "commit would delete them"
    )


def staged_entries(changes: bytes) -> Iterator[tuple[str, str, int, str]]:
    """The entries that changes for `git update-index --index-info` add to an index."""
    for record in filter(None, os.fsdecode(changes).split("\0")):
        details, _, path = record.partition("\t")
        mode, *rest = details.split(" ")
        if mode.strip("0"):
            object_id, stage = rest
            yield mode, object_id, int(stage), path


@dataclass(frozen=True)
class CheckedOut:
    """The paths of files that should be in a Checkout and aren't: those whose content
    a partial clone doesn't have, those that git refuses, and those in the place of
    another repository."""

    lacking: list[str]
    refused: list[str]
    kept_out: list[str]


def check_out(
    place: Path,
    head: Head,
    files: Path,
    saved: Collection[str],
    *,
    is_partial: bool = False,
    is_taken: Callable[[str], bool] = lambda path: False,
) -> CheckedOut:
    """Fill the index and the directory of a Checkout.

    `saved` are the paths of files that the Archive has a copy of. Those are left out
    here, as are files that weren't there when the Archive was made. `is_taken` says
    whether writing to a path would change what belongs to another repository.
    """
    index = load_index(place, head, files, is_partial=is_partial)
    left_out = {*saved, *_paths(files / NOT_ON_DISK), *_paths(files / INTENT_TO_ADD)}
    kept_out = {
        entry.path
        for entry in index.entries
        if not entry.is_submodule
        and entry.path not in left_out
        and is_taken(entry.path)
    }
    left_out |= kept_out
    lacking = sorted(index.missing - left_out)
    left_out |= index.missing
    from_history = [
        entry.path
        for entry in index.entries
        if not entry.stage and entry.path not in left_out
    ]
    _change_index(
        place, from_history,
        "checkout-index", "--force", "--index", "--quiet", "-z", "--stdin",
        settings=CHECKOUT_SETTINGS,
    )  # fmt: skip
    for path in index.modes.keys() & set(from_history):
        set_mode(place / path, index.modes[path])
    empty_tree = run_git(place, "hash-object", "-t", "tree", "--stdin", isolated=True)
    _change_index(
        place, _paths(files / INTENT_TO_ADD),
        "--literal-pathspecs", "reset", "--quiet", "--intent-to-add",
        "--pathspec-from-file=-", "--pathspec-file-nul", empty_tree.strip(),
    )  # fmt: skip
    for name in (SKIP_WORKTREE, ASSUME_UNCHANGED):
        _change_index(
            place, _paths(files / name), "update-index", "-z", f"--{name}", "--stdin"
        )
    return CheckedOut(lacking, index.refused, sorted(kept_out))


def accept_filtered(place: Path, files: Path, saved: Collection[str]) -> None:
    """Make git take restored files for unchanged that it stores in another form.

    That is what they were, but for some only a filter could show it, and nothing of an
    Archive may be run. So a stand-in gives git what it has stored for each file. Others
    need the settings of the user to have their line endings converted.
    """
    # git doesn't compare a file with one of these flags, and refuses to refresh it.
    flagged = {*_paths(files / SKIP_WORKTREE), *_paths(files / ASSUME_UNCHANGED)}
    listed = _paths(files / FILTERED)
    paths = [path for path in listed if path in saved and path not in flagged]
    if not paths:
        return
    filters = filter_attributes(place, paths, isolated=True)
    stand_ins = {f"filter.{it}.clean": STORED_CONTENT for it in filters.values()}
    converted = [path for path in paths if path not in filters]
    for some, settings in ((list(filters), stand_ins), (converted, _ANY_LINE_ENDING)):
        _change_index(
            place, some, "--literal-pathspecs", "add", "--refresh",
            "--pathspec-from-file=-", "--pathspec-file-nul", settings=settings,
        )  # fmt: skip


def _change_index(
    place: Path, paths: list[str], *command: str, settings: Mapping[str, str] = {}
) -> None:
    if paths:
        content = os.fsencode("".join(f"{path}\0" for path in paths))
        run_git(place, *command, stdin=content, isolated=True, settings=settings)


def restore_state_files(git_directory: Path, files: Path) -> None:
    """Move the files of an operation in progress to the Checkout's git directory.

    `parse_manifest` has made sure of their names.
    """
    for dirpath, _, filenames in os.walk(files / STATE):
        into = git_directory / os.path.relpath(dirpath, files / STATE)
        into.mkdir(exist_ok=True)
        for name in filenames:
            os.replace(os.path.join(dirpath, name), into / name)
    if (files / SPARSE_CHECKOUT).exists():
        (git_directory / "info").mkdir(exist_ok=True)
        os.replace(files / SPARSE_CHECKOUT, git_directory / "info/sparse-checkout")


def restore_worktree_settings(
    git_directory: Path, repository: Path, file: Path, name: str, set_aside: SetAside
) -> None:
    """Apply the settings of a sparse checkout, and set the others aside.

    `file` has the settings of one Checkout, and `name` is what to call it there.
    """
    if not file.exists():
        return
    found = sort_worktree_settings(read_settings(file, isolated=True))
    if found.others:
        set_aside.worktree_settings[git_directory] = (name, found.others)
    if found.harmless:
        _use_worktree_settings(repository)
        write_settings(git_directory / "config.worktree", found.harmless)


def _use_worktree_settings(repository: Path) -> None:
    """Make git read the `config.worktree` of each Checkout. See git-worktree(1)."""
    config = repository / "config"
    settings = read_settings(config, isolated=True)
    if any(setting.key == "extensions.worktreeconfig" for setting in settings):
        return
    if Setting("core.bare", "true") in settings:
        # Otherwise it would now apply to linked worktrees too.
        run_git(repository, "config", "--unset", "core.bare", isolated=True)
        write_settings(repository / "config.worktree", [Setting("core.bare", "true")])
    write_settings(config, [Setting("extensions.worktreeconfig", "true")])


def _read(file: Path) -> bytes:
    return file.read_bytes() if file.exists() else b""


def _paths(file: Path) -> list[str]:
    """The paths in a list, without those that an index can't have here."""
    paths = os.fsdecode(_read(file)).split("\0")
    return [path for path in paths if path and not is_refused_in_index(path)]


# What isn't in effect.


def write_set_aside(
    set_aside: SetAside, files: Path, repository: Path, root: Path, directory: Path
) -> None:
    """Put everything that isn't in effect into a new directory, with instructions.

    `repository` is the git directory of the restored repository at `root`.
    """
    directory.mkdir(parents=True)
    set_aside.directory = directory
    commands = set_aside.commands
    if set_aside.settings:
        write_settings(directory / CONFIG, set_aside.settings)
        commands.append(_append(directory / CONFIG, repository / "config"))
    if set_aside.worktree_settings:
        commands.append(
            f"git -C {_quoted(repository)} config extensions.worktreeConfig true"
        )
    for git_directory, (name, settings) in set_aside.worktree_settings.items():
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        write_settings(directory / name, settings)
        commands.append(_append(directory / name, git_directory / "config.worktree"))
    if set_aside.hooks:
        os.replace(files / HOOKS, directory / HOOKS)
        old, new = _quoted(directory / HOOKS), _quoted(repository / "hooks")
        if (directory / HOOKS).is_symlink():
            commands.append(f"cp -P {old} {new}")
        else:
            commands.append(f"mkdir -p {new} && cp -RP {old}/. {new}/")
    if set_aside.has_attributes:
        (directory / ATTRIBUTES).parent.mkdir()
        os.replace(files / ATTRIBUTES, directory / ATTRIBUTES)
        commands.append(
            f"cp {_quoted(directory / ATTRIBUTES)} {_quoted(repository / ATTRIBUTES)}"
        )
    text = _INSTRUCTIONS
    if commands:
        text += _HOW_TO_USE + "".join(f"    {command}\n" for command in commands)
    if set_aside.leftovers is not None:
        os.replace(set_aside.leftovers, directory / LEFTOVERS)
        text += "\n" * bool(commands) + _LEFTOVERS
        text += f"The repository is in {display_path(str(root))}.\n"
    (directory / HOW_TO_TURN_ON).write_bytes(text.encode())


_INSTRUCTIONS = """\
private-sync restored a repository, and left out what is in this directory. It can make
git run programs, or change what a git command does. An Archive can't show who made it,
so read these files before you turn them on. An editor shows all that is in them, while
a terminal obeys the control characters that a file may have.

"""
_HOW_TO_USE = """\
To use only some of the settings or hooks, copy just those. These commands turn on
everything of one kind:

"""
_LEFTOVERS = """\
git-directory/ has the rest of a git directory that git couldn't use when the Archive
was made. It is there to look things up in. Don't turn it back into a repository unless
you trust the Archive. Files called HEAD-not-in-effect were called HEAD, by which git
knows a repository.
"""


def _append(source: Path, target: Path) -> str:
    return f"cat {_quoted(source)} >> {_quoted(target)}"


def _quoted(path: Path) -> str:
    return shell_word(str(path))
