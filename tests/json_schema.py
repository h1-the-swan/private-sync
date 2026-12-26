"""A small JSON Schema validator for tests."""

_JSON_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def _same(left: object, right: object) -> bool:
    # JSON Schema equality: True is not 1, and 1.0 is not 1.
    return type(left) is type(right) and left == right


def validate(
    value: object, schema: dict, root: dict | None = None, where: str = "$"
) -> None:
    """Check `value` against the subset of JSON Schema that `schemas/` uses.

    The project has no runtime or test dependency on `jsonschema`. The supported
    keywords are listed in `known`, and any other keyword fails. `root` is the schema
    that `$ref` is looked up in, and defaults to `schema`.
    """
    root = schema if root is None else root
    known = {
        "$schema",
        "$id",
        "$defs",
        "title",
        "description",
        "$ref",
        "anyOf",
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
        validate(value, root["$defs"][name], root, where)
    if "anyOf" in schema:
        errors = []
        for option in schema["anyOf"]:
            try:
                validate(value, option, root, where)
                break
            except AssertionError as exc:
                errors.append(str(exc))
        else:
            raise AssertionError(f"{where}: matches nothing in anyOf: {errors}")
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
                validate(value[key], subschema, root, f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, entry in enumerate(value):
            validate(entry, schema["items"], root, f"{where}[{index}]")
