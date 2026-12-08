"""Declared graph, records, changes, receipts and the error type (CONTRACT-018)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
PROPERTY = re.compile(r"[a-z][a-z0-9_]{0,62}")
# What a declared property may be. Anything else is refused at declaration time.
PROPERTY_TYPES = frozenset({"string", "integer", "boolean"})
IDENT = re.compile(r"[A-Za-z0-9._:-]{1,128}")
MAX_RECORD_BYTES = 65536


class GraphError(Exception):
    """A refusal with a stable code: `unknown_type`, `precondition_failed`,
    `invalid_value`, `invalid_request`, `unavailable`, `permission_denied` or
    `capability_unavailable`. It never carries a property value."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class GraphSpec:
    graph: str
    node_types: frozenset[str] = frozenset()
    edge_types: frozenset[str] = frozenset()
    history: bool = False
    # type name -> property name -> scalar type. None: properties are not declared and any
    # scalars are accepted (a backend that stores them as JSON). A mapping: exactly these.
    properties: Mapping[str, Mapping[str, str]] | None = None


@dataclass(frozen=True)
class Node:
    id: str
    type: str
    properties: Mapping[str, object]
    version: int


@dataclass(frozen=True)
class Edge:
    id: str
    type: str
    source: str
    target: str
    properties: Mapping[str, object]
    version: int


@dataclass(frozen=True)
class PutNode:
    """Create or replace a node. `expect`: None no check, 0 must not exist, n at version n."""

    id: str
    type: str
    properties: Mapping[str, object] = field(default_factory=dict)
    expect: int | None = None


@dataclass(frozen=True)
class PutEdge:
    id: str
    type: str
    source: str
    target: str
    properties: Mapping[str, object] = field(default_factory=dict)
    expect: int | None = None


@dataclass(frozen=True)
class DeleteNode:
    """Delete a node that has no edges."""

    id: str
    expect: int | None = None


@dataclass(frozen=True)
class DeleteEdge:
    id: str
    expect: int | None = None


Change = PutNode | PutEdge | DeleteNode | DeleteEdge


@dataclass(frozen=True)
class Receipt:
    receipt_key: str
    revision: int
    changes: int


@dataclass(frozen=True)
class Revision:
    """One committed change: what the history and the change feed return."""

    revision: int
    entity: str
    kind: str
    operation: str
    version: int
    actor: str
    at: datetime
    properties: Mapping[str, object]
    # What a backend that keeps typed endpoints can say; None when it does not.
    type: str | None = None
    source: str | None = None
    target: str | None = None


def _names(value: object, what: str) -> frozenset[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise GraphError("invalid_request", what)
    names = frozenset(_name(v) for v in value)
    if len(names) != len(value):
        raise GraphError("invalid_request", what)
    return names


def _name(value: object) -> str:
    if not isinstance(value, str) or NAME.fullmatch(value) is None:
        raise GraphError("invalid_request", "name")
    return value


def parse_graph(settings: object) -> GraphSpec:
    """Validate the requirement settings against `graph-data.schema.json`."""
    if not isinstance(settings, Mapping) or "graph" not in settings:
        raise GraphError("invalid_request", "graph")
    if not set(settings) <= {
        "graph",
        "node_types",
        "edge_types",
        "history",
        "properties",
    }:
        raise GraphError("invalid_request", "graph")
    history = settings.get("history", False)
    if not isinstance(history, bool):
        raise GraphError("invalid_request", "history")
    nodes = _names(settings.get("node_types", ()), "node_types")
    edges = _names(settings.get("edge_types", ()), "edge_types")
    if nodes & edges:
        raise GraphError("invalid_request", "node_types")
    return GraphSpec(
        _name(settings["graph"]),
        nodes,
        edges,
        history,
        _declared(settings.get("properties"), nodes | edges),
    )


def _declared(
    value: object, types: frozenset[str]
) -> Mapping[str, Mapping[str, str]] | None:
    """`properties`: for each declared type, its property names and scalar types."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or not set(value) <= types:
        raise GraphError("invalid_request", "properties")
    declared: dict[str, Mapping[str, str]] = {}
    for kind in types:
        fields = value.get(kind, {})
        if not isinstance(fields, Mapping):
            raise GraphError("invalid_request", "properties")
        for name, scalar in fields.items():
            if (
                not isinstance(name, str)
                or PROPERTY.fullmatch(name) is None
                or name == "id"
                or scalar not in PROPERTY_TYPES
            ):
                raise GraphError("invalid_request", "properties")
        declared[kind] = dict(fields)
    return declared


def check_declared(
    properties: Mapping[str, object], declared: Mapping[str, str], what: str
) -> None:
    """Refuse a property the type does not declare, or one of the wrong scalar type. `None`
    removes a property and is always accepted for a declared one."""
    for name, value in properties.items():
        scalar = declared.get(name)
        if scalar is None:
            raise GraphError("invalid_value", what)
        if value is None:
            continue
        ok = (
            isinstance(value, str)
            if scalar == "string"
            else isinstance(value, bool)
            if scalar == "boolean"
            else isinstance(value, int) and not isinstance(value, bool)
        )
        if not ok:
            raise GraphError("invalid_value", name)


def check_properties(properties: object) -> Mapping[str, object]:
    """Properties are a JSON object of scalars and lists of scalars, bounded in size."""
    if not isinstance(properties, Mapping):
        raise GraphError("invalid_value", "properties")
    for key, value in properties.items():
        if not isinstance(key, str) or NAME.fullmatch(key.replace("_", "-")) is None:
            raise GraphError("invalid_value", "property")
        items = value if isinstance(value, list) else [value]
        if not all(v is None or isinstance(v, (str, int, float, bool)) for v in items):
            raise GraphError("invalid_value", key)
    try:
        size = len(json.dumps(properties, allow_nan=False).encode())
    except (TypeError, ValueError):
        raise GraphError("invalid_value", "properties") from None
    if size > MAX_RECORD_BYTES:
        raise GraphError("invalid_value", "properties")
    return properties
