"""`batten.data.graph/1` on Truss (CONTRACT-018, Truss CONTRACT-016).

Truss keeps the graph as UMF records and association relationships in its own `truss` schema
of the application's PostgreSQL database. This module owns the Batten side only:

- `catalog_document` turns the declared graph (node and edge types with their properties)
  into the UMF document Truss accepts: each node type is a record keyed `id`, each edge type
  an association relationship over every node type, keyed `id`.
- `provision_graph` installs Truss, accepts that document and grants the runtime login, as an
  operator step with an administrative connection.
- `TrussGraphBackend` is the `batten.graph.Backend`: it opens one transaction per call as
  the runtime login and uses `truss.graph.GraphInterface`.

`umf-truss` is imported when first used, so nothing else in Batten needs it installed. Truss
runs the catalog preparation with Bun, which must be on the host's path (or `bun`)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from batten.graph import (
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
)

from ._catalog import MODULE, catalog_document, node_record
from ._convert import (
    FEED_PREFIX,
    _change,
    _expected,
    _history,
    _keeps,
    _kind,
    _name,
    _properties,
    _refused,
    _revision,
    _values,
)
from ._host import Connect, _assembly, _open, _prepare, _truss, _unwrap
from ._provision import GraphRoles, provision_graph

__all__ = [
    "FEED_PREFIX",
    "GraphRoles",
    "TrussGraphBackend",
    "catalog_document",
    "provision_graph",
]


class TrussGraphBackend:
    """`batten.graph.Backend` over an installed and provisioned Truss graph. Every call opens
    its own connection with `connect`, runs one transaction and closes it. Truss admits one
    writer per installation at a time and refuses a second at once; writes in this process
    are serialized here, and a refusal from another process is `unavailable` (retry)."""

    def __init__(self, spec: GraphSpec, connect: Connect, *, bun: str = "bun") -> None:
        if spec.properties is None:
            raise ValueError("the Truss graph provider needs `properties` declared")
        self._spec, self._connect, self._bun = spec, connect, bun
        self._documents: tuple[Any, ...] | None = None
        self._write = asyncio.Lock()

    # -- plumbing -----------------------------------------------------------------------
    def _run(self, work: Callable[[Any, Any], Any], commit: bool = False) -> Any:
        """One transaction: `work(interface, tx)`. Runs in a thread."""
        _, graph, _ = _truss()
        connection = _open(self._connect)
        host = None
        try:
            host, assembly, tx = _assembly(connection)
            if self._documents is None:
                prepared = _prepare(assembly, self._spec, self._bun)
                self._documents = tuple(d.document for d in prepared.documents)
            interface = graph.GraphInterface(
                assembly, documents=self._documents, bun_executable=self._bun
            )
            result = work(interface, tx)
            host.detach()
            if commit:
                connection.commit()
            else:
                connection.rollback()
            return result
        except GraphError:
            if host is not None:
                host.detach()
            connection.rollback()
            raise
        except Exception as error:
            if host is not None:
                host.detach()
            if not connection.closed:
                connection.rollback()
            raise GraphError("unavailable", type(error).__name__) from None
        finally:
            connection.close()

    def _node_type(self, kind: str) -> Any:
        _, graph, _ = _truss()
        return graph.NodeType(self._spec.graph, MODULE, node_record(kind))

    def _edge_type(self, kind: str) -> Any:
        _, graph, _ = _truss()
        return graph.EdgeType(self._spec.graph, MODULE, kind)

    def _read_node(self, interface: Any, tx: Any, id: str) -> tuple[str, Any] | None:
        """The type and Truss object of node `id`, whichever of the declared types holds it."""
        _, graph, _ = _truss()
        for kind in sorted(self._spec.node_types):
            result = interface.read_object_by_key(
                tx, node_type=self._node_type(kind), key=(id,)
            )
            found = _unwrap(result, "read")
            if isinstance(found, graph.GraphObject):
                return kind, found
            if isinstance(found, graph.GraphRefused):
                raise _refused(found)
        return None

    def _read_edge(self, interface: Any, tx: Any, id: str) -> tuple[str, Any] | None:
        _, graph, _ = _truss()
        for kind in sorted(self._spec.edge_types):
            result = interface.read_edge_by_key(
                tx, edge_type=self._edge_type(kind), key=(id,)
            )
            found = _unwrap(result, "read")
            if isinstance(found, graph.GraphEdge):
                return kind, found
            if isinstance(found, graph.GraphRefused):
                raise _refused(found)
        return None

    def _node(self, kind: str, found: Any) -> Node:
        return Node(_name(found.key), kind, _properties(found.values), found.version)

    def _edge(self, found: Any) -> Edge:
        return Edge(
            _name(found.key),
            _kind(found.type.relationship_id),
            _name(found.source.key),
            _name(found.target.key),
            _properties(found.values),
            found.version,
        )

    # -- writes -------------------------------------------------------------------------
    async def apply(
        self,
        changes: Sequence[Change],
        receipt_key: str,
        actor: str,
        now: datetime,
        history: bool,
    ) -> Receipt:
        async with self._write:
            return await asyncio.to_thread(
                self._apply, tuple(changes), receipt_key, actor, now
            )

    def _apply(
        self,
        changes: tuple[Change, ...],
        receipt_key: str,
        actor: str,
        now: datetime,
    ) -> Receipt:
        def work(interface: Any, tx: Any) -> Receipt:
            _, graph, _ = _truss()
            operations = self._translate(interface, tx, changes, graph)
            result = _unwrap(
                interface.apply(
                    tx,
                    operations,
                    request_id=receipt_key,
                    actor=actor,
                    now=now.astimezone(UTC).isoformat(),
                ),
                "apply",
            )
            if isinstance(result, graph.GraphRefused):
                raise _refused(result)
            revision = (
                int(result.revision) + 1
                if result.revision
                else self._latest(interface, tx, result.results)
            )
            return Receipt(receipt_key, revision, len(changes))

        return self._run(work, commit=True)

    def _latest(self, interface: Any, tx: Any, results: Sequence[Any]) -> int:
        """A group that changed nothing commits nothing and has no revision of its own: it
        reports the newest revision of the entities it named, which made their state."""
        latest = 0
        for result in results:
            is_edge = hasattr(result.type, "relationship_id")
            page = _unwrap(
                interface.entity_revisions(
                    tx,
                    key=result.key,
                    limit=1,
                    **(
                        {"edge_type": result.type}
                        if is_edge
                        else {"node_type": result.type}
                    ),
                ),
                "history",
            )
            for found in getattr(page, "revisions", ()):
                latest = max(latest, int(found.revision) + 1)
        return latest

    def _translate(
        self, interface: Any, tx: Any, changes: tuple[Change, ...], graph: Any
    ) -> tuple[Any, ...]:
        # Ids are one namespace per graph, as in Batten's other stores: remember what this
        # batch creates, so a later change can name it before it is stored.
        made: dict[str, str] = {}

        def node_kind(id: str) -> str | None:
            if id in made:
                return made[id]
            found = self._read_node(interface, tx, id)
            return None if found is None else found[0]

        def edge_kind(id: str) -> str | None:
            found = self._read_edge(interface, tx, id)
            return None if found is None else found[0]

        operations: list[Any] = []
        for change in changes:
            if isinstance(change, PutNode):
                _keeps(node_kind(change.id), change.type)
                made[change.id] = change.type
                operations.append(self._put_node(graph, change))
            elif isinstance(change, PutEdge):
                _keeps(edge_kind(change.id), change.type)
                source, target = node_kind(change.source), node_kind(change.target)
                if source is None or target is None:
                    raise GraphError("precondition_failed", "endpoint")
                operations.append(self._put_edge(graph, change, (source, target)))
            else:
                find = node_kind if isinstance(change, DeleteNode) else edge_kind
                kind = find(change.id)
                if kind is None:
                    raise GraphError("precondition_failed", "missing")
                operations.append(self._delete(graph, change, kind))
        return tuple(operations)

    def _put_node(self, graph: Any, change: PutNode) -> Any:
        return graph.PutObject(
            type=self._node_type(change.type),
            key=(change.id,),
            values=(("id", change.id), *_values(change.properties)),
            expected=_expected(graph, change.expect),
        )

    def _put_edge(self, graph: Any, change: PutEdge, ends: tuple[str, str]) -> Any:
        source, target = (
            graph.NodeRef(self._node_type(kind), (name,))
            for kind, name in zip(ends, (change.source, change.target), strict=True)
        )
        return graph.PutEdge(
            type=self._edge_type(change.type),
            key=(change.id,),
            source=source,
            target=target,
            values=(("id", change.id), *_values(change.properties)),
            expected=_expected(graph, change.expect),
        )

    def _delete(self, graph: Any, change: DeleteNode | DeleteEdge, kind: str) -> Any:
        if isinstance(change, DeleteNode):
            return graph.DeleteObject(
                type=self._node_type(kind),
                key=(change.id,),
                expected=_expected(graph, change.expect),
            )
        return graph.DeleteEdge(
            type=self._edge_type(kind),
            key=(change.id,),
            expected=_expected(graph, change.expect),
        )

    # -- reads --------------------------------------------------------------------------
    async def get_node(self, id: str) -> Node | None:
        def work(interface: Any, tx: Any) -> Node | None:
            found = self._read_node(interface, tx, id)
            return None if found is None else self._node(*found)

        return await asyncio.to_thread(self._run, work)

    async def get_edge(self, id: str) -> Edge | None:
        def work(interface: Any, tx: Any) -> Edge | None:
            found = self._read_edge(interface, tx, id)
            return None if found is None else self._edge(found[1])

        return await asyncio.to_thread(self._run, work)

    async def edges(
        self, node: str, direction: str, edge_type: str | None, limit: int
    ) -> Sequence[Edge]:
        def work(interface: Any, tx: Any) -> list[Edge]:
            _, graph, _ = _truss()
            held = self._read_node(interface, tx, node)
            if held is None:
                return []
            kinds = [edge_type] if edge_type else sorted(self._spec.edge_types)
            found: list[Edge] = []
            for kind in kinds:
                page = _unwrap(
                    interface.list_incident_edges(
                        tx,
                        node_type=self._node_type(held[0]),
                        key=(node,),
                        direction=direction,
                        edge_type=self._edge_type(kind),
                        limit=limit,
                    ),
                    "edges",
                )
                if isinstance(page, graph.GraphRefused):
                    raise _refused(page)
                found += [self._edge(e) for e in page.edges]
            # Each type is in id order and cut at `limit`, so the first `limit` of all
            # of them, by id, are among these.
            return sorted(found, key=lambda e: e.id.encode())[:limit]

        return await asyncio.to_thread(self._run, work)

    async def history(self, entity: str, limit: int) -> Sequence[Revision]:
        kind, _, id = entity.partition(":")

        def work(interface: Any, tx: Any) -> list[Revision]:
            _, graph, _ = _truss()
            if kind == "node":
                held = self._read_node(interface, tx, id)
                target: dict[str, Any] = (
                    {} if held is None else {"node_type": self._node_type(held[0])}
                )
                label = None if held is None else held[0]
            else:
                found = self._read_edge(interface, tx, id)
                target = (
                    {} if found is None else {"edge_type": self._edge_type(found[0])}
                )
                label = None if found is None else found[0]
            if label is None:
                # Truss reads a history by key, and a deleted entity has none to read by.
                return []
            page = _unwrap(
                interface.entity_revisions(tx, key=(id,), limit=limit, **target),
                "history",
            )
            if isinstance(page, graph.GraphRefused):
                raise _refused(page)
            if not hasattr(page, "revisions"):
                raise GraphError("unavailable", "history")
            return [
                _history(entity, kind, label, r.revision, r) for r in page.revisions
            ]

        return await asyncio.to_thread(self._run, work)

    async def feed(self, after: int, limit: int) -> Sequence[Revision]:
        def work(interface: Any, tx: Any) -> list[Revision]:
            _, graph, _ = _truss()
            page = _unwrap(
                interface.read_feed_after(
                    tx,
                    after=None if after == 0 else f"{FEED_PREFIX}{after}",
                    limit=limit,
                    document_ids=(self._spec.graph,),
                ),
                "feed",
            )
            if isinstance(page, graph.GraphRefused):
                raise _refused(page)
            found: list[Revision] = []
            for transaction in page.transactions:
                revision = _revision(transaction.position)
                for change in transaction.changes:
                    is_edge = hasattr(change.type, "relationship_id")
                    kind = (
                        change.type.relationship_id
                        if is_edge
                        else _kind(change.type.record_id)
                    )
                    found.append(_change(revision, is_edge, kind, change))
            return found

        return await asyncio.to_thread(self._run, work)
