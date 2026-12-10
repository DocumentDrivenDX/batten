"""Declared graph, records, changes, receipts and the error type (CONTRACT-018).

The model is Truss's: a node is a record of a declared type, an edge an association between
two nodes of declared types, both addressed by (type, id) and carrying declared scalar
properties. A write is a group of changes with `any`, `absent` or `version n` preconditions
and a request id; history and the change feed are decoded revisions and whole committed
transactions, read after an opaque position."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
PROPERTY = re.compile(r"[a-z][a-z0-9_]{0,62}")
IDENT = re.compile(r"[A-Za-z0-9._:-]{1,128}")
# What a declared property may be. Anything else is refused at declaration time.
PROPERTY_TYPES = frozenset({"string", "integer", "boolean"})
MAX_RECORD_BYTES = 65536


class GraphError(Exception):
    """A refusal with a stable code: `unknown_type`, `precondition_failed`,
    `invalid_value`, `invalid_request`, `unavailable`, `permission_denied` or
    `capability_unavailable`. `detail` names what failed (for `precondition_failed`:
    `version`, `key_exists`, `not_found`, `has_edges`, `endpoint` or `request_conflict`). It
    never carries a property value."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class NodeSpec:
    properties: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class EdgeSpec:
    source: frozenset[str]
    target: frozenset[str]
    properties: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GraphSpec:
    graph: str
    nodes: Mapping[str, NodeSpec] = field(default_factory=dict)
    edges: Mapping[str, EdgeSpec] = field(default_factory=dict)
    history: bool = False

    @property
    def node_types(self) -> frozenset[str]:
        return frozenset(self.nodes)

    @property
    def edge_types(self) -> frozenset[str]:
        return frozenset(self.edges)


@dataclass(frozen=True)
class Ref:
    """A node or an edge: ids are unique within a type, and a type is one or the other."""

    type: str
    id: str


@dataclass(frozen=True)
class Expect:
    """A precondition on the entity a change names: `any`, `absent` or `version`."""

    kind: Literal["any", "absent", "version"]
    version: int | None = None


ANY = Expect("any")
ABSENT = Expect("absent")


def at_version(version: int) -> Expect:
    return Expect("version", version)


@dataclass(frozen=True)
class Node:
    type: str
    id: str
    properties: Mapping[str, object]
    version: int


@dataclass(frozen=True)
class Edge:
    type: str
    id: str
    source: Ref
    target: Ref
    properties: Mapping[str, object]
    version: int


@dataclass(frozen=True)
class PutNode:
    """Create the node or replace its properties: a property not given is absent after."""

    type: str
    id: str
    properties: Mapping[str, object] = field(default_factory=dict)
    expect: Expect = ANY


@dataclass(frozen=True)
class PutEdge:
    type: str
    id: str
    source: Ref
    target: Ref
    properties: Mapping[str, object] = field(default_factory=dict)
    expect: Expect = ANY


@dataclass(frozen=True)
class DeleteNode:
    """Delete a node that has no edges."""

    type: str
    id: str
    expect: Expect = ANY


@dataclass(frozen=True)
class DeleteEdge:
    type: str
    id: str
    expect: Expect = ANY


Change = PutNode | PutEdge | DeleteNode | DeleteEdge


@dataclass(frozen=True)
class Result:
    """What one change did. `unchanged`: the put equalled the stored entity, so nothing was
    written and the version stayed."""

    ref: Ref
    outcome: Literal["created", "changed", "unchanged", "deleted"]
    version: int


@dataclass(frozen=True)
class Receipt:
    """A group's outcome. Reusing a `request_id` with the same changes returns the original
    receipt with `replayed` set and writes nothing."""

    request_id: str
    results: tuple[Result, ...]
    replayed: bool = False
    # Identifies the committed group; empty when every change was unchanged and nothing was
    # committed. It is not a feed position: resume a feed only from a `next` it returned.
    revision: str = ""


@dataclass(frozen=True)
class EdgePage:
    edges: tuple[Edge, ...]
    continuation: str | None = None


@dataclass(frozen=True)
class Revision:
    """One committed change to one entity, decoded. A delete carries the properties it had.
    `source` and `target` are set for an edge."""

    ref: Ref
    version: int
    operation: Literal["create", "update", "delete"]
    properties: Mapping[str, object]
    actor: str
    at: datetime
    source: Ref | None = None
    target: Ref | None = None


@dataclass(frozen=True)
class HistoryPage:
    revisions: tuple[Revision, ...]
    continuation: str | None = None


@dataclass(frozen=True)
class Transaction:
    """The changes of one committed group, whole. `position` resumes the feed after it."""

    position: str
    changes: tuple[Revision, ...]


@dataclass(frozen=True)
class FeedPage:
    """`next` is the position to read after; it may advance past commits that changed
    nothing in this graph."""

    transactions: tuple[Transaction, ...]
    next: str


def _names(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not all(
        isinstance(k, str) and NAME.fullmatch(k) for k in value
    ):
        raise GraphError("invalid_request", what)
    return value


def _properties(value: object, what: str) -> Mapping[str, str]:
    if not isinstance(value, Mapping):
        raise GraphError("invalid_request", what)
    for name, scalar in value.items():
        if (
            not isinstance(name, str)
            or PROPERTY.fullmatch(name) is None
            or name == "id"
            or scalar not in PROPERTY_TYPES
        ):
            raise GraphError("invalid_request", what)
    return dict(value)


def _ends(value: object, nodes: Mapping[str, NodeSpec], what: str) -> frozenset[str]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v in nodes for v in value)
    ):
        raise GraphError("invalid_request", what)
    return frozenset(value)


def parse_graph(settings: object) -> GraphSpec:
    """Validate the requirement settings against `graph-data.schema.json`."""
    if not isinstance(settings, Mapping) or "graph" not in settings:
        raise GraphError("invalid_request", "graph")
    if not set(settings) <= {"graph", "node_types", "edge_types", "history"}:
        raise GraphError("invalid_request", "graph")
    name, history = settings["graph"], settings.get("history", False)
    if not isinstance(name, str) or NAME.fullmatch(name) is None:
        raise GraphError("invalid_request", "graph")
    if not isinstance(history, bool):
        raise GraphError("invalid_request", "history")
    nodes = {
        kind: NodeSpec(_properties(props, kind))
        for kind, props in _names(settings.get("node_types", {}), "node_types").items()
    }
    edges: dict[str, EdgeSpec] = {}
    for kind, entry in _names(settings.get("edge_types", {}), "edge_types").items():
        if (
            kind in nodes
            or not isinstance(entry, Mapping)
            or not set(entry) <= {"source", "target", "properties"}
        ):
            raise GraphError("invalid_request", kind)
        edges[kind] = EdgeSpec(
            _ends(entry.get("source"), nodes, kind),
            _ends(entry.get("target"), nodes, kind),
            _properties(entry.get("properties", {}), kind),
        )
    return GraphSpec(name, nodes, edges, history)


def check_properties(
    properties: object, declared: Mapping[str, str], what: str
) -> None:
    """Properties must be declared and of the declared scalar type; `None` removes one."""
    if not isinstance(properties, Mapping):
        raise GraphError("invalid_value", what)
    for name, value in properties.items():
        scalar = declared.get(name) if isinstance(name, str) else None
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
    size = sum(len(str(k)) + len(str(v)) for k, v in properties.items())
    if size > MAX_RECORD_BYTES:
        raise GraphError("invalid_value", what)
