"""Declared graph, records, changes, receipts and the error type (CONTRACT-018)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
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
    if not set(settings) <= {"graph", "node_types", "edge_types", "history"}:
        raise GraphError("invalid_request", "graph")
    history = settings.get("history", False)
    if not isinstance(history, bool):
        raise GraphError("invalid_request", "history")
    return GraphSpec(
        _name(settings["graph"]),
        _names(settings.get("node_types", ()), "node_types"),
        _names(settings.get("edge_types", ()), "edge_types"),
        history,
    )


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


def change_digest(changes: Sequence[Change]) -> str:
    """The canonical hash of a list of changes, which a store keeps to tell a replay of a
    `receipt_key` from a different request under the same key."""
    text = json.dumps(
        [[type(c).__name__, asdict(c)] for c in changes], sort_keys=True, default=str
    )
    return hashlib.sha256(text.encode()).hexdigest()
