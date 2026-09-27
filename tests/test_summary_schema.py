import json
from pathlib import Path

import pytest

from private_sync.planner import build_sync_plan, summary_data

SCHEMA_PATH = Path(__file__).parent.parent / "schemas/private-sync-summary.schema.json"

_JSON_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "null": type(None),
}


def _same(left: object, right: object) -> bool:
    # JSON Schema equality: True is not 1, and 1.0 is not 1.
    return type(left) is type(right) and left == right


def _validate(value: object, schema: dict, root: dict, where: str = "$") -> None:
    """Check `value` against the subset of JSON Schema the summary schema uses.

    The project has no runtime or test dependency on `jsonschema`, so this covers
    only $ref, type, const, enum, minimum, required, properties,
    additionalProperties and items, and fails loudly on anything else.
    """
    known = {
        "$schema",
        "$id",
        "$defs",
        "title",
        "$ref",
        "type",
        "const",
        "enum",
        "minimum",
        "required",
        "properties",
        "additionalProperties",
        "items",
    }
    unknown = set(schema) - known
    assert not unknown, f"{where}: validator does not support {sorted(unknown)}"

    if "$ref" in schema:
        name = schema["$ref"].removeprefix("#/$defs/")
        _validate(value, root["$defs"][name], root, where)
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        matches = any(
            isinstance(value, _JSON_TYPES[name])
            and not (name == "integer" and isinstance(value, bool))
            for name in types
        )
        assert matches, f"{where}: {value!r} is not {types}"
    if "const" in schema:
        assert _same(
            value, schema["const"]
        ), f"{where}: {value!r} != {schema['const']!r}"
    if "enum" in schema:
        assert any(
            _same(value, option) for option in schema["enum"]
        ), f"{where}: {value!r} not in {schema['enum']}"
    if "minimum" in schema and isinstance(value, int):
        assert value >= schema["minimum"], f"{where}: {value} < minimum"
    if isinstance(value, dict):
        for key in schema.get("required", []):
            assert key in value, f"{where}: missing {key!r}"
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = set(value) - set(properties)
            assert not extra, f"{where}: unexpected {sorted(extra)}"
        for key, subschema in properties.items():
            if key in value:
                _validate(value[key], subschema, root, f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, entry in enumerate(value):
            _validate(entry, schema["items"], root, f"{where}[{index}]")


def _write_bytes(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_summary_json_validates_against_schema(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "node_modules" / "pkg" / "index.js", 256)
    _write_bytes(repo / "large.bin", 2 * 1024 * 1024)
    for index in range(3):
        _write_bytes(repo / f"part{index}.bin", 600 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, max_file_mb=1)
    payload = json.loads(json.dumps(summary_data(plan, "laptop", tmp_path / "target")))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert payload["ignored"] and payload["oversized"] and payload["trimmed"]
    _validate(payload, schema, schema)


def test_validator_rejects_wrong_category_in_section() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    entry = {
        "path": "a.bin",
        "category": "trimmed",
        "path_type": "file",
        "size_bytes": 1,
        "human_size": "1B",
        "reason": "r",
        "rule_source": None,
        "pattern": None,
    }

    with pytest.raises(AssertionError, match="trimmed"):
        _validate([entry], schema["properties"]["oversized"], schema)


def test_schema_rejects_measured_ignored_entry() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    entry = {
        "path": "node_modules",
        "category": "ignored",
        "path_type": "directory",
        "size_bytes": 0,
        "human_size": "0B",
        "reason": "r",
        "rule_source": "defaults",
        "pattern": "node_modules",
    }

    with pytest.raises(AssertionError, match="size_bytes"):
        _validate([entry], schema["properties"]["ignored"], schema)
