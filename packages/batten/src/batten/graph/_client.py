"""Client for `batten.data.graph/1` (CONTRACT-018): typed, audited, idempotent writes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Protocol, TypeVar

from batten.contracts import Actor

from ._values import (
    IDENT,
    Change,
    DeleteEdge,
    DeleteNode,
    Edge,
    GraphError,
    GraphSpec,
    Node,
    PutEdge,
    PutNode,
    Receipt,
    Revision,
    check_declared,
    check_properties,
)

MAX_CHANGES = 100
MAX_LIST = 200
T = TypeVar("T")
Clock = Callable[[], datetime]


class Backend(Protocol):
    """Storage. `apply` is atomic and idempotent by `receipt_key`; every other method reads."""

    async def apply(
        self,
        changes: Sequence[Change],
        receipt_key: str,
        actor: str,
        now: datetime,
        history: bool,
    ) -> Receipt: ...

    async def get_node(self, id: str) -> Node | None: ...

    async def get_edge(self, id: str) -> Edge | None: ...

    async def edges(
        self, node: str, direction: str, edge_type: str | None, limit: int
    ) -> Sequence[Edge]: ...

    async def history(self, entity: str, limit: int) -> Sequence[Revision]: ...

    async def feed(self, after: int, limit: int) -> Sequence[Revision]: ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


def _ident(value: object, what: str) -> str:
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise GraphError("invalid_request", what)
    return value


def _limit(limit: object) -> int:
    if type(limit) is not int or not 1 <= limit <= MAX_LIST:
        raise GraphError("invalid_request", "limit")
    return limit


class Graph:
    def __init__(
        self,
        spec: GraphSpec,
        backend: Backend,
        actor: Actor,
        authority: Authority | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._spec, self._backend, self._actor = spec, backend, actor
        self._authority, self._clock = authority, clock

    async def get_node(self, id: str) -> Node | None:
        _ident(id, "id")
        return await self._run("graph:get", False, lambda: self._typed_node(id))

    async def _typed_node(self, id: str) -> Node | None:
        node = await self._backend.get_node(id)
        return node if node and node.type in self._spec.node_types else None

    async def get_edge(self, id: str) -> Edge | None:
        _ident(id, "id")
        return await self._run("graph:get", False, lambda: self._typed_edge(id))

    async def _typed_edge(self, id: str) -> Edge | None:
        edge = await self._backend.get_edge(id)
        return edge if edge and edge.type in self._spec.edge_types else None

    async def neighbors(
        self,
        node: str,
        *,
        direction: str = "both",
        edge_type: str | None = None,
        limit: int = 50,
    ) -> Sequence[Edge]:
        """The edges touching `node`, exactly, in id order; no query language."""
        _ident(node, "node")
        if direction not in ("out", "in", "both"):
            raise GraphError("invalid_request", "direction")
        if edge_type is not None and edge_type not in self._spec.edge_types:
            raise GraphError("unknown_type", edge_type)
        count = _limit(limit)
        return await self._run(
            "graph:neighbors",
            False,
            lambda: self._backend.edges(node, direction, edge_type, count),
        )

    async def apply(self, changes: Sequence[Change], *, receipt_key: str) -> Receipt:
        """Commit all changes or none. A repeated `receipt_key` returns the first receipt."""
        _ident(receipt_key, "receipt_key")
        if not changes or len(changes) > MAX_CHANGES:
            raise GraphError("invalid_request", "changes")
        for change in changes:
            self._validate(change)
        return await self._run(
            "graph:apply",
            True,
            lambda: self._backend.apply(
                changes,
                receipt_key,
                self._actor.subject,
                self._clock(),
                self._spec.history,
            ),
        )

    def _validate(self, change: Change) -> None:
        if isinstance(change, PutNode):
            self._known(change.type, self._spec.node_types)
            _ident(change.id, "id")
            self._properties(change.type, change.properties)
        elif isinstance(change, PutEdge):
            self._known(change.type, self._spec.edge_types)
            _ident(change.id, "id")
            _ident(change.source, "source")
            _ident(change.target, "target")
            self._properties(change.type, change.properties)
        elif isinstance(change, (DeleteNode, DeleteEdge)):
            _ident(change.id, "id")
        else:
            raise GraphError("invalid_request", "change")
        expect = change.expect
        if expect is not None and (type(expect) is not int or expect < 0):
            raise GraphError("invalid_request", "expect")

    def _properties(self, kind: str, properties: object) -> None:
        checked = check_properties(properties)
        declared = self._spec.properties
        if declared is not None:
            check_declared(checked, declared.get(kind, {}), kind)

    @staticmethod
    def _known(kind: str, declared: frozenset[str]) -> None:
        if kind not in declared:
            raise GraphError("unknown_type", str(kind))

    async def history(self, entity: str, limit: int = 50) -> Sequence[Revision]:
        """Committed revisions of `node:<id>` or `edge:<id>`, newest first. Needs `history`."""
        self._needs_history()
        _ident(entity, "entity")
        count = _limit(limit)
        return await self._run(
            "graph:history", False, lambda: self._backend.history(entity, count)
        )

    async def feed(self, after: int = 0, limit: int = 100) -> Sequence[Revision]:
        """Committed changes with revision above `after`, oldest first. Needs `history`."""
        self._needs_history()
        if type(after) is not int or after < 0:
            raise GraphError("invalid_request", "after")
        count = _limit(limit)
        return await self._run(
            "graph:feed", False, lambda: self._backend.feed(after, count)
        )

    def _needs_history(self) -> None:
        if not self._spec.history:
            raise GraphError("capability_unavailable", "history")

    async def _run(
        self, name: str, mutation: bool, call: Callable[[], Awaitable[T]]
    ) -> T:
        outcome = "ok"
        try:
            if self._authority is not None:
                await self._authority.check(name)
            return await call()
        except GraphError as error:
            outcome = error.code
            raise
        finally:
            if self._authority is not None:
                await self._authority.observe(name, outcome, mutation)


class GraphContext(Protocol):
    def graph(self) -> Graph: ...


def graph(context: GraphContext) -> Graph:
    return context.graph()


def create_graph(
    spec: GraphSpec,
    backend: Backend,
    actor: Actor,
    authority: Authority | None = None,
    clock: Clock = lambda: datetime.now(UTC),
) -> Graph:
    return Graph(spec, backend, actor, authority, clock)
