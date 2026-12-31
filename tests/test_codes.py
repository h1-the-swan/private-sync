"""Every stable code must be described in the schema of the JSON output."""

import ast
import importlib
import inspect
import pkgutil
from collections.abc import Iterator

from json_helpers import SCHEMA

import private_sync
from private_sync import errors
from private_sync.databases import SQLITE_LEFT_OUT
from private_sync.large_items import LARGE_DIRECTORY, LARGE_FILE
from private_sync.layers import LAYERS, GitState
from private_sync.preview import VERY_LARGE_HISTORY

# For each class or function that takes codes: the positions of its codes, with the
# definitions in the schema that describe them.
NOTICE_CODES = ("problem_code", "note_code", "archive_notice_code")
TAKES_CODES = {
    "Notice": {0: NOTICE_CODES},
    "RuleWarning": {0: ("warning_code",)},
    "Suggestion": {0: ("suggestion_code",)},
    "Withheld": {0: ("suggestion_code",), 1: ("withheld_code",)},
    "CodedError": {1: ("error_code",)},
    "ProjectError": {1: ("error_code",)},
    "RulesError": {1: ("error_code",)},
    "ExplainError": {1: ("error_code",)},
    "error_document": {0: ("error_code",)},
    "error_entry": {1: ("error_code",)},
}

# Codes that come from one of the other places.
ELSEWHERE = ("path_error_code(exc)", "exc.code", "error.code")


def described(*definitions: str) -> set[str]:
    entries = [
        entry for name in definitions for entry in SCHEMA["$defs"][name]["anyOf"]
    ]
    assert all(entry["description"] for entry in entries)
    return {entry["const"] for entry in entries}


def calls() -> Iterator[tuple[str, dict, ast.Call]]:
    """Every call in the package, with the names of the module it is in."""
    for info in pkgutil.iter_modules(private_sync.__path__):
        if info.name == "__main__":
            continue
        module = importlib.import_module(f"private_sync.{info.name}")
        for node in ast.walk(ast.parse(inspect.getsource(module))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                yield info.name, vars(module), node


def test_every_code_that_can_be_reported_is_described() -> None:
    used: dict[tuple[str, ...], set[str]] = {}
    for module, names, call in calls():
        for position, definitions in TAKES_CODES.get(call.func.id, {}).items():
            source = ast.unparse(call)
            where = f"{module}: {source}"
            assert len(call.args) > position, f"{where} gives its code by name"
            argument = call.args[position]
            if ast.unparse(argument) in ELSEWHERE:
                continue
            assert isinstance(argument, ast.Name), f"{where} needs a constant"
            code = names[argument.id]
            assert code in described(*definitions), f"{where} isn't in the schema"
            used.setdefault(definitions, set()).add(code)

    assert used[NOTICE_CODES] == described(*NOTICE_CODES)
    warnings = used["warning_code",] | {VERY_LARGE_HISTORY}
    assert warnings == described("warning_code")
    assert used["suggestion_code",] == described("suggestion_code")
    assert used["withheld_code",] == described("withheld_code")
    assert {LARGE_DIRECTORY, LARGE_FILE} == described("large_item_code")
    assert {SQLITE_LEFT_OUT} == described("database_code")


def test_error_codes_match_the_schema() -> None:
    codes = {value for name, value in vars(errors).items() if name.isupper()}

    assert codes == described("error_code")


def test_layers_and_git_states_match_the_schema() -> None:
    assert described("layer") == {layer.name for layer in LAYERS}
    states = {state.name.lower().replace("_", "-") for state in GitState}
    assert described("git_state") == states


def test_every_definition_is_used() -> None:
    used: set[str] = set()

    def visit(value: object) -> None:
        if isinstance(value, dict):
            if "$ref" in value:
                used.add(value["$ref"].removeprefix("#/$defs/"))
            value = list(value.values())
        if isinstance(value, list):
            for entry in value:
                visit(entry)

    visit(SCHEMA)

    assert set(SCHEMA["$defs"]) - used == {"archive_notice_code"}
