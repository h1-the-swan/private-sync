"""How an Archive stores what git knows beside the history, in its directory `git/`.

There, `config`, `info/` and `hooks/` are those of the repository. Each Checkout has a
directory of its own with the same name as the one for its files. The lists of paths in
it end each path with a NUL.

The history is in `history.bundle`. For a shallow or partial clone, `objects/`,
`shallow` and `packed-refs` take its place, with the same names and content as in a git
directory.

`lfs/objects/` has files from the store of Git LFS, and `lfs/checked-out` lists those
that the Archive has as files of a Checkout: a SHA-256 and a path in the Archive for
each, with a NUL after both. `git-crypt/keys/` has the keys of git-crypt, and
`worktrees/<name>/git-crypt/keys/` those that only a linked worktree has.

A nested repository has the same in `nested/<number>/`, in place of the top of the
Archive. The files of its Checkouts are where they were in the Checkout around them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# The code of a problem with anything in it.
GIT_STATE = "git-state-not-saved"

GIT_DIRECTORY = "git"
BUNDLE = f"{GIT_DIRECTORY}/history.bundle"
NESTED = "nested"
# In place of all others, a copy of a git directory that git can't use.
GIT_COPY = f"{GIT_DIRECTORY}/directory"
# Stands in that copy for a `.git` that is a file or symlink and leads nowhere.
DOT_GIT = "dot-git"
CONFIG = "config"
HOOKS = "hooks"
EXCLUDE = "info/exclude"
ATTRIBUTES = "info/attributes"
LFS_OBJECTS = "lfs/objects"
LFS_CHECKED_OUT = "lfs/checked-out"
GIT_CRYPT_KEYS = "git-crypt/keys"

# The changes that lead from HEAD to the index, as `git update-index --index-info` reads
# them. Without this file, the index is the same as HEAD.
INDEX_CHANGES = "index"
INTENT_TO_ADD = "intent-to-add"
SKIP_WORKTREE = "skip-worktree"
ASSUME_UNCHANGED = "assume-unchanged"
# Paths in the index that had no file.
NOT_ON_DISK = "not-on-disk"
# Files without changes whose bytes git stores in another form. That is the work of a
# filter, such as that of Git LFS, or of attributes and settings, as for line endings.
FILTERED = "filtered"
# The modes of files that the history has, where they aren't the usual ones. Each has
# four octal digits and a NUL before the path. See `file_modes`.
MODES = "modes"
# What `git status` said, for people.
STATUS = "status"
WORKTREE_CONFIG = "config.worktree"
SPARSE_CHECKOUT = "sparse-checkout"
# Holds files from the Checkout's git directory, under their own names.
STATE = "state"

FILES_OF_CHECKOUT = (
    INDEX_CHANGES, INTENT_TO_ADD, SKIP_WORKTREE, ASSUME_UNCHANGED, NOT_ON_DISK,
    FILTERED, MODES, STATUS, WORKTREE_CONFIG, SPARSE_CHECKOUT,
)  # fmt: skip

# What git keeps in the git directory of a Checkout about something it has begun.
STATE_FILES = (
    "AUTO_MERGE", "BISECT_ANCESTORS_OK", "BISECT_EXPECTED_REV", "BISECT_FIRST_PARENT",
    "BISECT_HEAD", "BISECT_LOG", "BISECT_NAMES", "BISECT_RUN", "BISECT_START",
    "BISECT_TERMS", "CHERRY_PICK_HEAD", "MERGE_AUTOSTASH", "MERGE_HEAD", "MERGE_MODE",
    "MERGE_MSG", "ORIG_HEAD", "REBASE_HEAD", "REVERT_HEAD", "SQUASH_MSG",
)  # fmt: skip
STATE_DIRECTORIES = ("rebase-apply", "rebase-merge", "sequencer")
# Refs that each Checkout has for itself. git keeps those of the main checkout with the
# refs of the repository.
REFS_OF_CHECKOUT = ("refs/bisect", "refs/rewritten", "refs/worktree")

# Files in those directories that list what is still to be done.
TODO_LISTS = (
    "rebase-merge/git-rebase-todo", "rebase-merge/done", "sequencer/todo",
)  # fmt: skip

_BUILT_IN_STRATEGIES = {"octopus", "ort", "ours", "recursive", "resolve", "subtree"}


def checkout_directory(worktree: str | None) -> str:
    """The directory in an Archive that stands for a Checkout, from git's name."""
    return "main" if worktree is None else f"worktrees/{worktree}"


def git_directories(git_directory: Path) -> dict[str | None, Path]:
    """Where git keeps the index and state of each Checkout, by its name for the
    worktree, and None for the main one. Also has those that can't be used."""
    linked = sorted((git_directory / "worktrees").glob("*"))
    return {None: git_directory} | {place.name: place for place in linked}


def git_files_directory(worktree: str | None) -> str:
    """The directory in an Archive with the git files of a Checkout. For one of a nested
    repository, it is below that of the repository."""
    return f"{GIT_DIRECTORY}/{checkout_directory(worktree)}"


@dataclass(frozen=True)
class Operation:
    """Something git has begun in a Checkout and not finished, such as a rebase.

    `programs` are the lines in its files that name programs. git runs them when the
    operation is continued.
    """

    name: str
    programs: list[str] = field(default_factory=list)


def operations(state: Path) -> list[Operation]:
    """What is in progress, by the state files in a directory. They can be anyone's."""
    found = []
    if (state / "rebase-merge").is_dir() or (state / "rebase-apply/rebasing").exists():
        found.append(Operation("rebase", _programs(state)))
    elif (state / "rebase-apply").is_dir():
        found.append(Operation("git am"))
    if (state / "MERGE_HEAD").exists():
        found.append(Operation("merge"))
    todo = _text(state / "sequencer/todo")
    if (state / "REVERT_HEAD").exists() or re.match(r"\s*revert\b", todo):
        found.append(Operation("revert", _programs(state)))
    elif todo or ((state / "CHERRY_PICK_HEAD").exists() and not found):
        found.append(Operation("cherry-pick", _programs(state)))
    if (state / "BISECT_LOG").exists():
        found.append(Operation("bisect"))
    return found


def _programs(state: Path) -> list[str]:
    programs = [
        line.strip()
        for name in ("rebase-merge/git-rebase-todo", "sequencer/todo")
        for line in _text(state / name).splitlines()
        if re.match(r"\s*(exec|x)\s", line)
    ]
    # git runs `git-merge-<strategy>`.
    strategies = [_text(state / "rebase-merge/strategy").strip()]
    options = _text(state / "sequencer/opts")
    strategies += re.findall(r"^\s*strategy\s*=\s*(.*)$", options, re.M | re.I)
    programs += [
        f"merge strategy {name}"
        for name in strategies
        if name and name.strip('"') not in _BUILT_IN_STRATEGIES
    ]
    return programs


def _text(file: Path) -> str:
    try:
        return file.read_bytes().decode(errors="surrogateescape")
    except OSError:
        return ""
