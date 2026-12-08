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
    EdgePage,
    Expect,
    FeedPage,
    GraphError,
    GraphSpec,
    HistoryPage,
    Node,
    PutEdge,
    PutNode,
    Receipt,
    Ref,
    check_properties,
)

MAX_CHANGES = 100
MAX_LIST = 200
T = TypeVar("T")
Clock = Callable[[], datetime]


class Backend(Protocol):
    """Storage. `apply` is atomic and idempotent by `request_id`; every other method reads.
    Pages carry opaque continuation tokens and positions the backend issued."""

    async def apply(
        self, changes: Sequence[Change], request_id: str, actor: str, now: datetime
    ) -> Receipt: ...

    async def get_node(self, ref: Ref) -> Node | None: ...

    async def get_edge(self, ref: Ref) -> Edge | None: ...

    async def edges(
        self,
        node: Ref,
        direction: str,
        edge_type: str | None,
        limit: int,
        after: str | None,
    ) -> EdgePage: ...

    async def history(self, ref: Ref, limit: int, after: str | None) -> HistoryPage: ...

    async def feed(self, after: str | None, limit: int) -> FeedPage: ...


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


def _token(value: object, what: str) -> str | None:
    if value is not None and (not isinstance(value, str) or not 0 < len(value) <= 512):
        raise GraphError("invalid_request", what)
    return value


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

    async def get_node(self, type: str, id: str) -> Node | None:
        ref = self._ref(type, id, self._spec.node_types)
        return await self._run("graph:get", False, lambda: self._backend.get_node(ref))

    async def get_edge(self, type: str, id: str) -> Edge | None:
        ref = self._ref(type, id, self._spec.edge_types)
        return await self._run("graph:get", False, lambda: self._backend.get_edge(ref))

    async def neighbors(
        self,
        node: Ref,
        *,
        direction: str = "both",
        edge_type: str | None = None,
        limit: int = 50,
        after: str | None = None,
    ) -> EdgePage:
        """The edges touching `node`, ordered by edge type then id, a page at a time:
        `after` is the previous page's `continuation`."""
        self._ref(node.type, node.id, self._spec.node_types)
        if direction not in ("out", "in", "both"):
            raise GraphError("invalid_request", "direction")
        if edge_type is not None and edge_type not in self._spec.edge_types:
            raise GraphError("unknown_type", edge_type)
        count, cursor = _limit(limit), _token(after, "after")
        return await self._run(
            "graph:neighbors",
            False,
            lambda: self._backend.edges(node, direction, edge_type, count, cursor),
        )

    async def apply(self, changes: Sequence[Change], *, request_id: str) -> Receipt:
        """Commit all changes or none. A repeated `request_id` with the same changes returns
        the original receipt; with different changes it is `precondition_failed`."""
        _ident(request_id, "request_id")
        if not changes or len(changes) > MAX_CHANGES:
            raise GraphError("invalid_request", "changes")
        for change in changes:
            self._validate(change)
        return await self._run(
            "graph:apply",
            True,
            lambda: self._backend.apply(
                changes, request_id, self._actor.subject, self._clock()
            ),
        )

    def _validate(self, change: Change) -> None:
        if isinstance(change, PutNode):
            self._ref(change.type, change.id, self._spec.node_types)
            check_properties(
                change.properties, self._spec.nodes[change.type].properties, change.type
            )
        elif isinstance(change, PutEdge):
            self._ref(change.type, change.id, self._spec.edge_types)
            spec = self._spec.edges[change.type]
            for end, allowed in (
                (change.source, spec.source),
                (change.target, spec.target),
            ):
                self._ref(end.type, end.id, self._spec.node_types)
                if end.type not in allowed:
                    raise GraphError("precondition_failed", "endpoint")
            check_properties(change.properties, spec.properties, change.type)
        elif isinstance(change, DeleteNode):
            self._ref(change.type, change.id, self._spec.node_types)
        elif isinstance(change, DeleteEdge):
            self._ref(change.type, change.id, self._spec.edge_types)
        else:
            raise GraphError("invalid_request", "change")
        self._expect(change.expect)

    @staticmethod
    def _expect(expect: object) -> None:
        if not isinstance(expect, Expect) or (
            expect.kind == "version"
            and (type(expect.version) is not int or expect.version < 1)
        ):
            raise GraphError("invalid_request", "expect")

    @staticmethod
    def _ref(kind: object, id: object, declared: frozenset[str]) -> Ref:
        if not isinstance(kind, str) or kind not in declared:
            raise GraphError("unknown_type", str(kind))
        return Ref(kind, _ident(id, "id"))

    async def history(
        self, type: str, id: str, limit: int = 50, after: str | None = None
    ) -> HistoryPage:
        """Committed revisions of one node or edge, newest first, a page at a time. Needs
        `history`. A provider may return none for an entity that was deleted: the feed is
        the complete record."""
        self._needs_history()
        known = self._spec.node_types | self._spec.edge_types
        ref = self._ref(type, id, known)
        count, cursor = _limit(limit), _token(after, "after")
        return await self._run(
            "graph:history", False, lambda: self._backend.history(ref, count, cursor)
        )

    async def feed(self, after: str | None = None, limit: int = 100) -> FeedPage:
        """Whole committed transactions after a position, oldest first; start with `None`
        and resume from `next`. A position is opaque and comes only from a feed page. Needs
        `history`."""
        self._needs_history()
        count, cursor = _limit(limit), _token(after, "after")
        return await self._run(
            "graph:feed", False, lambda: self._backend.feed(cursor, count)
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
