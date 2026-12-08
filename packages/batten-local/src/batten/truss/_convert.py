"""Truss results as Batten records, and Truss refusals as Batten errors."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from batten.graph import (
    GraphError,
    Revision,
)

FEED_PREFIX = "truss-graph-feed/0.1:"

REFUSALS = {
    "version_conflict": "precondition_failed",
    "key_conflict": "precondition_failed",
    "not_found": "precondition_failed",
    "has_edges": "precondition_failed",
    "endpoint_violation": "precondition_failed",
    "request_conflict": "precondition_failed",
    "multiplicity": "precondition_failed",
    "invalid": "invalid_value",
    "unsupported": "invalid_request",
}


def _refused(value: Any) -> GraphError:
    kind = str(getattr(value, "kind", "invalid"))
    return GraphError(REFUSALS.get(kind, "unavailable"), kind)


def _plain(value: Any) -> object:
    """An exact Truss value as a Python scalar; None for what Batten does not store."""
    kind = getattr(value, "kind", None)
    if kind == "string":
        return value.text
    if kind == "integer":
        return int(value.text)
    if kind == "boolean" or hasattr(value, "value"):
        return value.value
    return None


def _properties(values: Sequence[tuple[str, Any]]) -> dict[str, object]:
    found = {name: _plain(value) for name, value in values if name != "id"}
    return {name: value for name, value in found.items() if value is not None}


def _name(key: Sequence[Any]) -> str:
    return str(key[0].text)


def _revision(position: str) -> int:
    return int(position.removeprefix(FEED_PREFIX))


def _keeps(held: str | None, kind: str) -> None:
    """A node or edge keeps the type it was created with."""
    if held is not None and held != kind:
        raise GraphError("precondition_failed", "type")


def _expected(graph: Any, expect: int | None) -> Any:
    if expect is None:
        return graph.ExpectAny()
    return graph.ExpectAbsent() if expect == 0 else graph.ExpectVersion(expect)


def _kind(identifier: str) -> str:
    """The Batten type name of a Truss record or relationship id."""
    return identifier.removeprefix("n-").removeprefix("e-")


def _values(properties: Mapping[str, object]) -> tuple[tuple[str, object], ...]:
    # An absent property is how Truss says None.
    return tuple((n, v) for n, v in properties.items() if v is not None)


def _who(asserted: Sequence[tuple[str, Any]], fallback: str) -> tuple[str, datetime]:
    entries = {name: _plain(value) for name, value in asserted}
    actor = str(entries.get("actor", ""))
    moment = entries.get("now")
    try:
        at = datetime.fromisoformat(str(moment))
    except ValueError:
        at = datetime.fromisoformat(fallback.replace("Z", "+00:00"))
    return actor, at


def _history(entity: str, kind: str, label: str, revision: str, found: Any) -> Revision:
    actor, at = _who(found.actor, found.committed_at)
    return Revision(
        int(revision) + 1,
        entity,
        kind,
        "delete" if found.operation == "delete" else "put",
        found.version,
        actor,
        at,
        _properties(found.values),
        label,
        None if found.source is None else _name(found.source.key),
        None if found.target is None else _name(found.target.key),
    )


def _change(revision: int, is_edge: bool, label: str, change: Any) -> Revision:
    kind = "edge" if is_edge else "node"
    actor, at = _who(change.actor, change.at)
    return Revision(
        revision,
        f"{kind}:{_name(change.key)}",
        kind,
        "delete" if change.operation == "delete" else "put",
        change.version,
        actor,
        at,
        _properties(change.values),
        label,
        None if change.source is None else _name(change.source.key),
        None if change.target is None else _name(change.target.key),
    )
