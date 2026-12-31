import pytest
from json_schema import validate

SCHEMA = {
    "type": "object",
    "required": ["version", "ignored"],
    "additionalProperties": False,
    "properties": {
        "version": {"const": "1.0"},
        "warning": {"type": ["string", "null"]},
        "code": {"anyOf": [{"const": "a", "description": "A."}, {"const": "b"}]},
        "ignored": {"type": "array", "items": {"$ref": "#/$defs/ignored"}},
    },
    "$defs": {
        "ignored": {
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {"type": "string"},
                "kind": {"enum": ["file", "directory"]},
                "size": {"type": "integer", "minimum": 0},
            },
        }
    },
}


def test_matching_document_is_accepted() -> None:
    entry = {"path": "a", "kind": "file", "size": 0}

    validate(
        {"version": "1.0", "warning": None, "code": "b", "ignored": [entry]}, SCHEMA
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"version": "2.0"}, "version"),
        ({"warning": 3}, "warning"),
        ({"code": "c"}, r"code: matches nothing in anyOf"),
        ({"extra": 1}, "unexpected"),
        ({"ignored": [{}]}, r"ignored\[0\]: missing 'path'"),
        ({"ignored": [{"path": "a", "kind": "socket"}]}, "socket"),
        ({"ignored": [{"path": "a", "size": None}]}, "size"),
        ({"ignored": [{"path": "a", "size": True}]}, "size"),
        ({"ignored": [{"path": "a", "size": -1}]}, "minimum"),
    ],
)
def test_document_that_breaks_the_schema_is_rejected(
    change: dict, message: str
) -> None:
    with pytest.raises(AssertionError, match=message):
        validate({"version": "1.0", "ignored": []} | change, SCHEMA)


def test_unknown_schema_keyword_is_rejected() -> None:
    with pytest.raises(AssertionError, match="does not support"):
        validate("a", {"type": "string", "pattern": "a"})
