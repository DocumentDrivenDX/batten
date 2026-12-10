"""A small JSON Schema subset for checking model output: enough to refuse a wrong shape."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "boolean": bool,
    "array": list,
    "object": dict,
    "null": type(None),
}


def _kind(value: object, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    expected = _TYPES.get(name)
    return expected is not None and isinstance(value, expected)


def supported(schema: object) -> bool:
    """True when every keyword is one `valid` understands."""
    if not isinstance(schema, Mapping):
        return False
    known = {"type", "properties", "required", "items", "enum", "additionalProperties"}
    if not set(schema) <= known:
        return False
    nested: list[object] = [*schema.get("properties", {}).values()]
    if "items" in schema:
        nested.append(schema["items"])
    return all(supported(n) for n in nested)


def _object(value: dict[str, object], schema: Mapping[str, object]) -> bool:
    props = schema.get("properties")
    props = props if isinstance(props, Mapping) else {}
    required = schema.get("required")
    if isinstance(required, Sequence) and any(k not in value for k in required):
        return False
    if schema.get("additionalProperties") is False and set(value) - set(props):
        return False
    return all(valid(value[k], sub) for k, sub in props.items() if k in value)


def valid(value: object, schema: Mapping[str, object]) -> bool:
    kind = schema.get("type")
    options = schema.get("enum")
    if isinstance(kind, str) and not _kind(value, kind):
        return False
    if isinstance(options, Sequence) and value not in options:
        return False
    if isinstance(value, dict):
        return _object(value, schema)
    sub = schema.get("items")
    if isinstance(value, list) and isinstance(sub, Mapping):
        return all(valid(v, sub) for v in value)
    return True
