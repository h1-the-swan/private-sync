"""Assign files to Layers, from facts about each file and nothing else."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from private_sync.built_in_ignores import built_in_reason

# Raise this whenever `assign`, or how its facts are found, changes a file's Layer.
ASSIGNMENT_RULES_VERSION = 5

# Files below these sizes, in bytes, are small enough for `small-private`.
SMALL_FILE_LIMIT = 16 * 1024
SMALL_TEXT_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class Layer:
    name: str
    description: str


UNSAVED = Layer("unsaved", "modified files, and untracked files not gitignored")
HISTORY = Layer(
    "history", "commits, refs, stashes, staged content and related git data"
)
SMALL_PRIVATE = Layer("small-private", "other small files, such as gitignored ones")
EVERYTHING_ELSE = Layer("everything-else", "any other file in the main checkout")
EXTRAS = Layer("extras", "any other file in a linked worktree, or moved by a Rule")

# In the order a Cut-off includes them.
LAYERS = (UNSAVED, HISTORY, SMALL_PRIVATE, EVERYTHING_ELSE, EXTRAS)


# What a Rule says in place of a Layer name to leave content out.
NEVER = "never"


@dataclass(frozen=True, slots=True)
class Rule:
    """One line of a Project's Rules. `layer` is None for `never`."""

    line: int
    layer: str | None
    pattern: str

    def __str__(self) -> str:
        return f"{self.layer or NEVER} {self.pattern}"


class GitState(StrEnum):
    """What git says about a file. The values are used in reasons."""

    MODIFIED = "modified"
    HIDDEN_EDIT = "modified, and hidden by skip-worktree or assume-unchanged"
    UNTRACKED = "untracked"
    # Whether it is can't be told without running a git filter.
    POSSIBLY_MODIFIED = "tracked, and possibly modified behind a git filter"
    CLEAN = "tracked and unchanged"
    # git stores what a filter makes of the file, which can be a mere reference to it.
    FILTERED = "tracked and unchanged, but git stores it through a filter"
    # As with line endings, which git may store and write in another form.
    CONVERTED = "tracked and unchanged, but a checkout would write other bytes"
    # As in a partial clone, which gets such content when it needs it.
    REMOTE_ONLY = "tracked and unchanged, but only a remote has it"
    GITIGNORED = "gitignored"
    NO_GIT = "no git state"
    # Beside a nested bare repository, or in a repository that a Rule leaves out.
    NESTED = "in a nested repository"


_UNSAVED_STATES = (
    GitState.MODIFIED,
    GitState.HIDDEN_EDIT,
    GitState.UNTRACKED,
    GitState.POSSIBLY_MODIFIED,
)

# Files that git tracks, though the history here doesn't have these bytes. Someone
# chose to track them, so a name that is usually not worth saving doesn't count.
_ONLY_ON_DISK = (GitState.FILTERED, GitState.CONVERTED, GitState.REMOTE_ONLY)


@dataclass(frozen=True, slots=True)
class FileFacts:
    """Everything the Layer of a file depends on.

    `built_in_ignore` is the built-in pattern that matches the file or a directory above
    it, and `rule` is the Rule that does. `is_text` is needed only when
    `depends_on_text` says so.
    """

    git_state: GitState
    size: int
    is_text: bool | None = None
    built_in_ignore: str | None = None
    in_linked_worktree: bool = False
    rule: Rule | None = None


@dataclass(frozen=True, slots=True)
class Assignment:
    """A Layer's name, or None for an Ignored file, and why.

    `rule` is the pattern that decided it, if one did. `rule_line` is its line in the
    Project's Rules, and None for a built-in ignore.
    """

    layer: str | None
    reason: str
    rule: str | None = None
    rule_line: int | None = None


def layers_through(cut_off: Layer) -> tuple[Layer, ...]:
    """The Layers that an Archive with this Cut-off includes."""
    return LAYERS[: LAYERS.index(cut_off) + 1]


def layers_from(name: str | None) -> tuple[Layer, ...]:
    """The Cut-offs that include a Layer: itself and every later one."""
    names = [layer.name for layer in LAYERS]
    return LAYERS[names.index(name) :] if name is not None else ()


def assign(facts: FileFacts) -> Assignment:
    state = facts.git_state
    if state is GitState.CLEAN:
        # Even with a Rule, because nothing can take a file out of git's history.
        return Assignment(HISTORY.name, state.value)
    if facts.rule is not None:
        return assign_by_rule(facts.rule)
    if state in _UNSAVED_STATES:
        return Assignment(UNSAVED.name, state.value)
    if facts.built_in_ignore is not None and state not in _ONLY_ON_DISK:
        return built_in_assignment(facts.built_in_ignore)
    if state is GitState.NESTED:
        return Assignment(UNSAVED.name, state.value)
    if facts.size < SMALL_FILE_LIMIT:
        return Assignment(SMALL_PRIVATE.name, f"{state.value}, under 16 KB")
    if facts.size < SMALL_TEXT_LIMIT and facts.is_text:
        return Assignment(SMALL_PRIVATE.name, f"{state.value}, text under 1 MB")
    layer = EXTRAS if facts.in_linked_worktree else EVERYTHING_ELSE
    return Assignment(layer.name, f"{state.value}, not small")


def assign_by_rule(rule: Rule) -> Assignment:
    return Assignment(rule.layer, "Rule", rule.pattern, rule.line)


def built_in_assignment(pattern: str) -> Assignment:
    return Assignment(None, built_in_reason(pattern), pattern)


def is_unsaved(facts: FileFacts, assignment: Assignment) -> bool:
    """Whether a file is in `unsaved`, or would be if no Rule had moved it."""
    without_rule = assign(replace(facts, rule=None))
    return UNSAVED.name in (assignment.layer, without_rule.layer)


def depends_on_text(facts: FileFacts) -> bool:
    """Whether `is_text` affects the Layer, so callers can avoid reading the file."""
    if not SMALL_FILE_LIMIT <= facts.size < SMALL_TEXT_LIMIT:
        return False
    return assign(replace(facts, is_text=True)) != assign(replace(facts, is_text=False))
