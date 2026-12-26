"""Assign files to Layers, from facts about each file and nothing else."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

# Raise this whenever `assign`, or how its facts are found, changes a file's Layer.
ASSIGNMENT_RULES_VERSION = 1

# Files below these sizes, in bytes, are small enough for `small-private`.
SMALL_FILE_LIMIT = 16 * 1024
SMALL_TEXT_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class Layer:
    name: str
    description: str


UNSAVED = Layer("unsaved", "modified files, and untracked files not gitignored")
HISTORY = Layer("history", "commits, refs, stashes and staged content")
SMALL_PRIVATE = Layer("small-private", "other small files, such as gitignored ones")
EVERYTHING_ELSE = Layer("everything-else", "any other file in the main checkout")
EXTRAS = Layer("extras", "any other file in a linked worktree")

# In the order a Cut-off includes them.
LAYERS = (UNSAVED, HISTORY, SMALL_PRIVATE, EVERYTHING_ELSE, EXTRAS)


class GitState(StrEnum):
    """What git says about a file. The values are used in reasons."""

    MODIFIED = "modified"
    HIDDEN_EDIT = "modified, and hidden by skip-worktree or assume-unchanged"
    UNTRACKED = "untracked"
    CLEAN = "tracked and unchanged"
    GITIGNORED = "gitignored"
    NO_GIT = "no git state"
    # The outer repository reports a nested repository or submodule as one entry.
    NESTED = "in a nested repository"


_UNSAVED_STATES = (GitState.MODIFIED, GitState.HIDDEN_EDIT, GitState.UNTRACKED)


@dataclass(frozen=True, slots=True)
class FileFacts:
    """Everything the Layer of a file depends on.

    `built_in_ignore` is the built-in pattern that matches the file or a directory above
    it. `is_text` is needed only when `depends_on_text` says so.
    """

    git_state: GitState
    size: int
    is_text: bool | None = None
    built_in_ignore: str | None = None
    in_linked_worktree: bool = False


@dataclass(frozen=True, slots=True)
class Assignment:
    """A Layer's name, or None for an Ignored file, and why.

    `rule` is the pattern that decided it, if one did.
    """

    layer: str | None
    reason: str
    rule: str | None = None


def assign(facts: FileFacts) -> Assignment:
    state = facts.git_state
    if state in _UNSAVED_STATES:
        return Assignment(UNSAVED.name, state.value)
    if state is GitState.CLEAN:
        return Assignment(HISTORY.name, state.value)
    if facts.built_in_ignore is not None:
        return Assignment(None, "built-in ignore", facts.built_in_ignore)
    if state is GitState.NESTED:
        return Assignment(UNSAVED.name, state.value)
    if facts.size < SMALL_FILE_LIMIT:
        return Assignment(SMALL_PRIVATE.name, f"{state.value}, under 16 KB")
    if facts.size < SMALL_TEXT_LIMIT and facts.is_text:
        return Assignment(SMALL_PRIVATE.name, f"{state.value}, text under 1 MB")
    layer = EXTRAS if facts.in_linked_worktree else EVERYTHING_ELSE
    return Assignment(layer.name, f"{state.value}, not small")


def depends_on_text(facts: FileFacts) -> bool:
    """Whether `is_text` affects the Layer, so callers can avoid reading the file."""
    if not SMALL_FILE_LIMIT <= facts.size < SMALL_TEXT_LIMIT:
        return False
    return assign(replace(facts, is_text=True)) != assign(replace(facts, is_text=False))
