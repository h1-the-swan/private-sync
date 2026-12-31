import pytest

from private_sync.layers import (
    LAYERS,
    FileFacts,
    GitState,
    Rule,
    assign,
    depends_on_text,
    layers_from,
)

KB = 1024
MB = 1024 * 1024


def _layer(state: GitState, size: int = 10, **facts: object) -> str | None:
    return assign(FileFacts(git_state=state, size=size, **facts)).layer


def test_layers_are_in_order() -> None:
    assert [layer.name for layer in LAYERS] == [
        "unsaved",
        "history",
        "small-private",
        "everything-else",
        "extras",
    ]


@pytest.mark.parametrize(
    "state", [GitState.MODIFIED, GitState.HIDDEN_EDIT, GitState.UNTRACKED]
)
def test_unsaved_work_wins_over_a_built_in_ignore(state: GitState) -> None:
    assert _layer(state, 5 * MB, built_in_ignore="build") == "unsaved"


def test_clean_tracked_file_is_covered_by_history() -> None:
    assert _layer(GitState.CLEAN, built_in_ignore="build") == "history"


@pytest.mark.parametrize(
    "state", [GitState.GITIGNORED, GitState.NO_GIT, GitState.NESTED]
)
def test_built_in_ignore_applies_to_other_files(state: GitState) -> None:
    assignment = assign(
        FileFacts(git_state=state, size=10, built_in_ignore="node_modules")
    )

    assert assignment.layer is None
    assert assignment.rule == "node_modules"


def test_file_in_a_nested_repository_is_unsaved() -> None:
    assert _layer(GitState.NESTED, 5 * MB) == "unsaved"


@pytest.mark.parametrize("state", [GitState.GITIGNORED, GitState.NO_GIT])
@pytest.mark.parametrize(
    ("size", "is_text", "layer"),
    [
        (0, True, "small-private"),
        (16 * KB - 1, False, "small-private"),
        (16 * KB, False, "everything-else"),
        (16 * KB, True, "small-private"),
        (MB - 1, True, "small-private"),
        (MB - 1, False, "everything-else"),
        (MB, True, "everything-else"),
    ],
)
def test_private_files_are_split_by_size(
    state: GitState, size: int, is_text: bool, layer: str
) -> None:
    assert _layer(state, size, is_text=is_text) == layer


def test_large_file_in_a_linked_worktree_is_extras() -> None:
    facts = {"is_text": False, "in_linked_worktree": True}

    assert _layer(GitState.GITIGNORED, 16 * KB, **facts) == "extras"
    assert _layer(GitState.GITIGNORED, 10, **facts) == "small-private"
    assert _layer(GitState.NO_GIT, MB, **facts) == "extras"


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (FileFacts(GitState.GITIGNORED, 16 * KB - 1), False),
        (FileFacts(GitState.GITIGNORED, 16 * KB), True),
        (FileFacts(GitState.GITIGNORED, MB), False),
        (FileFacts(GitState.MODIFIED, 16 * KB), False),
        (FileFacts(GitState.CLEAN, 16 * KB), False),
        (FileFacts(GitState.GITIGNORED, 16 * KB, built_in_ignore="dist"), False),
    ],
)
def test_first_bytes_matter_only_between_the_two_limits(
    facts: FileFacts, expected: bool
) -> None:
    assert depends_on_text(facts) is expected


@pytest.mark.parametrize("state", [s for s in GitState if s is not GitState.CLEAN])
@pytest.mark.parametrize("built_in_ignore", [None, "build"])
def test_rule_decides_before_git_state_and_built_in_ignores(
    state: GitState, built_in_ignore: str | None
) -> None:
    facts = {"size": 20 * KB, "built_in_ignore": built_in_ignore}
    move = Rule(3, "extras", "*.bin")
    leave_out = Rule(4, None, "*.bin")

    moved = assign(FileFacts(git_state=state, rule=move, **facts))
    left_out = assign(FileFacts(git_state=state, rule=leave_out, **facts))

    assert (moved.layer, moved.rule, moved.rule_line) == ("extras", "*.bin", 3)
    assert (left_out.layer, left_out.rule, left_out.rule_line) == (None, "*.bin", 4)


@pytest.mark.parametrize("layer", [None, "small-private"])
def test_rule_does_not_change_a_clean_tracked_file(layer: str | None) -> None:
    assignment = assign(FileFacts(GitState.CLEAN, 10, rule=Rule(1, layer, "a")))

    assert (assignment.layer, assignment.rule) == ("history", None)


def test_first_bytes_do_not_matter_when_a_rule_decides() -> None:
    facts = FileFacts(GitState.GITIGNORED, 16 * KB, rule=Rule(1, "extras", "a"))

    assert depends_on_text(facts) is False


@pytest.mark.parametrize(
    ("layer", "expected"),
    [
        ("small-private", ["small-private", "everything-else", "extras"]),
        ("extras", ["extras"]),
        (None, []),
    ],
)
def test_cut_offs_that_include_a_layer(layer: str | None, expected: list[str]) -> None:
    assert [found.name for found in layers_from(layer)] == expected
