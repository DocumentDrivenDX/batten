"""Truss results as Batten records, and Truss refusals as Batten errors."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from batten.graph import (
    ABSENT,
    ANY,
    Expect,
    GraphError,
    Ref,
    Revision,
)

# Truss refusal kinds as Batten (code, detail).
REFUSALS = {
    "version_conflict": ("precondition_failed", "version"),
    "key_conflict": ("precondition_failed", "key_exists"),
    "not_found": ("precondition_failed", "not_found"),
    "has_edges": ("precondition_failed", "has_edges"),
    "endpoint_violation": ("precondition_failed", "endpoint"),
    "request_conflict": ("precondition_failed", "request_conflict"),
    "multiplicity": ("precondition_failed", "multiplicity"),
    "invalid": ("invalid_value", "invalid"),
    "unsupported": ("invalid_request", "unsupported"),
}


def refused(value: Any) -> GraphError:
    kind = str(getattr(value, "kind", "invalid"))
    code, detail = REFUSALS.get(kind, ("unavailable", kind))
    return GraphError(code, detail)


def plain(value: Any) -> object:
    """An exact Truss value as a Python scalar; None for what Batten does not store."""
    kind = getattr(value, "kind", None)
    if kind == "string":
        return value.text
    if kind == "integer":
        return int(value.text)
    if kind == "boolean" or hasattr(value, "value"):
        return value.value
    return None


def properties(values: Sequence[tuple[str, Any]]) -> dict[str, object]:
    found = {name: plain(value) for name, value in values if name != "id"}
    return {name: value for name, value in found.items() if value is not None}


def name(key: Sequence[Any]) -> str:
    return str(key[0].text)


def kind_of(identifier: str) -> str:
    """The Batten node type name of a Truss record id."""
    return identifier.removeprefix("n-")


def ref_of(kind: Any, key: Sequence[Any]) -> Ref:
    """The Batten reference of a Truss node or edge type and key."""
    relationship = getattr(kind, "relationship_id", None)
    return Ref(relationship or kind_of(kind.record_id), name(key))


def values(props: Mapping[str, object]) -> tuple[tuple[str, object], ...]:
    # An absent property is how Truss says None.
    return tuple((n, v) for n, v in props.items() if v is not None)


def expected(graph: Any, expect: Expect) -> Any:
    if expect == ANY:
        return graph.ExpectAny()
    if expect == ABSENT:
        return graph.ExpectAbsent()
    assert expect.version is not None
    return graph.ExpectVersion(expect.version)


def _who(asserted: Sequence[tuple[str, Any]], fallback: str) -> tuple[str, datetime]:
    entries = {n: plain(v) for n, v in asserted}
    try:
        at = datetime.fromisoformat(str(entries.get("now")))
    except ValueError:
        at = datetime.fromisoformat(fallback.replace("Z", "+00:00"))
    return str(entries.get("actor", "")), at


def revision(ref: Ref, found: Any) -> Revision:
    """A Truss history revision or feed change as a Batten revision of `ref`."""
    actor, at = _who(found.actor, getattr(found, "committed_at", None) or found.at)
    return Revision(
        ref,
        found.version,
        found.operation,
        properties(found.values),
        actor,
        at,
        None if found.source is None else end(found.source),
        None if found.target is None else end(found.target),
    )


def end(ref: Any) -> Ref:
    return Ref(kind_of(ref.type.record_id), name(ref.key))
