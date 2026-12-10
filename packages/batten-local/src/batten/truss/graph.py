"""`batten.data.graph/1` on Truss (CONTRACT-018, Truss CONTRACT-016).

Truss keeps the graph as UMF records and association relationships in its own `truss` schema
of the application's PostgreSQL database, and Batten's graph contract is shaped like it:

- `catalog_document` turns the declared graph into the UMF document Truss accepts: each node
  type is a record keyed `id`, each edge type an association relationship between its
  declared source and target types.
- `provision_graph` installs Truss, accepts that document and grants the runtime login, as
  an operator step with an administrative connection.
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
    EdgePage,
    FeedPage,
    GraphError,
    GraphSpec,
    HistoryPage,
    Node,
    PutEdge,
    PutNode,
    Receipt,
    Ref,
    Result,
    Transaction,
)

from . import _convert as convert
from ._catalog import MODULE, catalog_document, node_record
from ._host import Connect, _assembly, _open, _prepare, _truss, _unwrap
from ._lakebase import GraphInstall
from ._provision import GraphRoles, provision_graph

__all__ = [
    "GraphInstall",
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

    def _is_edge(self, kind: str) -> bool:
        return kind in self._spec.edges

    def _checked(self, found: Any) -> Any:
        """The value of a Truss read, or the Batten error for its refusal."""
        _, graph, _ = _truss()
        if isinstance(found, graph.GraphRefused):
            raise convert.refused(found)
        return found

    # -- writes -------------------------------------------------------------------------
    async def apply(
        self, changes: Sequence[Change], request_id: str, actor: str, now: datetime
    ) -> Receipt:
        async with self._write:
            return await asyncio.to_thread(
                self._apply, tuple(changes), request_id, actor, now
            )

    def _apply(
        self, changes: tuple[Change, ...], request_id: str, actor: str, now: datetime
    ) -> Receipt:
        def work(interface: Any, tx: Any) -> Receipt:
            _, graph, _ = _truss()
            applied = self._checked(
                _unwrap(
                    interface.apply(
                        tx,
                        tuple(self._operation(graph, c) for c in changes),
                        request_id=request_id,
                        actor=actor,
                        now=now.astimezone(UTC).isoformat(),
                    ),
                    "apply",
                )
            )
            results = tuple(
                Result(convert.ref_of(r.type, r.key), r.outcome, r.version)
                for r in applied.results
            )
            return Receipt(request_id, results, applied.replayed, str(applied.revision))

        return self._run(work, commit=True)

    def _operation(self, graph: Any, change: Change) -> Any:
        expect = convert.expected(graph, change.expect)
        if isinstance(change, PutNode):
            return graph.PutObject(
                type=self._node_type(change.type),
                key=(change.id,),
                values=(("id", change.id), *convert.values(change.properties)),
                expected=expect,
            )
        if isinstance(change, PutEdge):
            return graph.PutEdge(
                type=self._edge_type(change.type),
                key=(change.id,),
                source=graph.NodeRef(
                    self._node_type(change.source.type), (change.source.id,)
                ),
                target=graph.NodeRef(
                    self._node_type(change.target.type), (change.target.id,)
                ),
                values=(("id", change.id), *convert.values(change.properties)),
                expected=expect,
            )
        if isinstance(change, DeleteNode):
            return graph.DeleteObject(
                type=self._node_type(change.type), key=(change.id,), expected=expect
            )
        assert isinstance(change, DeleteEdge)
        return graph.DeleteEdge(
            type=self._edge_type(change.type), key=(change.id,), expected=expect
        )

    # -- reads --------------------------------------------------------------------------
    async def get_node(self, ref: Ref) -> Node | None:
        def work(interface: Any, tx: Any) -> Node | None:
            _, graph, _ = _truss()
            found = self._checked(
                _unwrap(
                    interface.read_object_by_key(
                        tx, node_type=self._node_type(ref.type), key=(ref.id,)
                    ),
                    "read",
                )
            )
            if not isinstance(found, graph.GraphObject):
                return None
            return Node(
                ref.type, ref.id, convert.properties(found.values), found.version
            )

        return await asyncio.to_thread(self._run, work)

    async def get_edge(self, ref: Ref) -> Edge | None:
        def work(interface: Any, tx: Any) -> Edge | None:
            _, graph, _ = _truss()
            found = self._checked(
                _unwrap(
                    interface.read_edge_by_key(
                        tx, edge_type=self._edge_type(ref.type), key=(ref.id,)
                    ),
                    "read",
                )
            )
            return self._edge(found) if isinstance(found, graph.GraphEdge) else None

        return await asyncio.to_thread(self._run, work)

    def _edge(self, found: Any) -> Edge:
        return Edge(
            found.type.relationship_id,
            convert.name(found.key),
            convert.end(found.source),
            convert.end(found.target),
            convert.properties(found.values),
            found.version,
        )

    async def edges(
        self,
        node: Ref,
        direction: str,
        edge_type: str | None,
        limit: int,
        after: str | None,
    ) -> EdgePage:
        def work(interface: Any, tx: Any) -> EdgePage:
            _, graph, _ = _truss()
            page = self._checked(
                _unwrap(
                    interface.list_incident_edges(
                        tx,
                        node_type=self._node_type(node.type),
                        key=(node.id,),
                        direction=direction,
                        edge_type=None
                        if edge_type is None
                        else self._edge_type(edge_type),
                        limit=limit,
                        continuation=after,
                    ),
                    "edges",
                )
            )
            if not hasattr(page, "edges"):
                return EdgePage(())  # the node does not exist
            return EdgePage(tuple(self._edge(e) for e in page.edges), page.continuation)

        return await asyncio.to_thread(self._run, work)

    async def history(self, ref: Ref, limit: int, after: str | None) -> HistoryPage:
        if after is not None and not after.isdigit():
            raise GraphError("invalid_request", "after")

        def work(interface: Any, tx: Any) -> HistoryPage:
            target = (
                {"edge_type": self._edge_type(ref.type)}
                if self._is_edge(ref.type)
                else {"node_type": self._node_type(ref.type)}
            )
            page = self._checked(
                _unwrap(
                    interface.entity_revisions(
                        tx,
                        key=(ref.id,),
                        limit=limit,
                        continuation=None if after is None else int(after),
                        **target,
                    ),
                    "history",
                )
            )
            if not hasattr(page, "revisions"):
                # Not found (Truss reads a history by key, so a deleted entity has none) or
                # not retained.
                return HistoryPage(())
            found = tuple(convert.revision(ref, r) for r in page.revisions)
            token = None if page.continuation is None else str(page.continuation)
            return HistoryPage(found, token)

        return await asyncio.to_thread(self._run, work)

    async def feed(self, after: str | None, limit: int) -> FeedPage:
        def work(interface: Any, tx: Any) -> FeedPage:
            page = self._checked(
                _unwrap(
                    interface.read_feed_after(
                        tx, after=after, limit=limit, document_ids=(self._spec.graph,)
                    ),
                    "feed",
                )
            )
            return FeedPage(
                tuple(
                    Transaction(t.position, tuple(self._change(c) for c in t.changes))
                    for t in page.transactions
                ),
                page.next,
            )

        return await asyncio.to_thread(self._run, work)

    def _change(self, change: Any) -> Any:
        return convert.revision(convert.ref_of(change.type, change.key), change)
