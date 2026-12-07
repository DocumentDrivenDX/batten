"""The graph store on PostgreSQL: one locked head row per graph serializes commits, so the
committed revisions are always a prefix and a feed reader never skips one."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any, LiteralString, TypeVar, cast

from batten.graph import (
    Change,
    DeleteNode,
    Edge,
    GraphError,
    Node,
    PutEdge,
    PutNode,
    Receipt,
    Revision,
    change_digest,
)
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
)
from psycopg import AsyncCursor, errors, sql

T = TypeVar("T")
HEADS = (
    "CREATE TABLE {schema}.graph_heads ("
    ' scope text COLLATE "C" NOT NULL, graph text COLLATE "C" NOT NULL,'
    " revision bigint NOT NULL CHECK (revision >= 0), PRIMARY KEY (scope, graph))"
)
NODES = (
    "CREATE TABLE {schema}.graph_nodes ("
    ' scope text COLLATE "C" NOT NULL, graph text COLLATE "C" NOT NULL,'
    ' id text COLLATE "C" NOT NULL, type text NOT NULL, props text NOT NULL,'
    " version bigint NOT NULL CHECK (version >= 1), PRIMARY KEY (scope, graph, id))"
)
EDGES = (
    "CREATE TABLE {schema}.graph_edges ("
    ' scope text COLLATE "C" NOT NULL, graph text COLLATE "C" NOT NULL,'
    ' id text COLLATE "C" NOT NULL, type text NOT NULL,'
    ' source text COLLATE "C" NOT NULL, target text COLLATE "C" NOT NULL,'
    " props text NOT NULL, version bigint NOT NULL CHECK (version >= 1),"
    " PRIMARY KEY (scope, graph, id),"
    " FOREIGN KEY (scope, graph, source) REFERENCES {schema}.graph_nodes (scope, graph, id)"
    " ON DELETE RESTRICT,"
    " FOREIGN KEY (scope, graph, target) REFERENCES {schema}.graph_nodes (scope, graph, id)"
    " ON DELETE RESTRICT)"
)
EDGES_SOURCE = (
    "CREATE INDEX graph_edges_source ON {schema}.graph_edges (scope, graph, source, id)"
)
EDGES_TARGET = (
    "CREATE INDEX graph_edges_target ON {schema}.graph_edges (scope, graph, target, id)"
)
COMMITS = (
    "CREATE TABLE {schema}.graph_commits ("
    ' scope text COLLATE "C" NOT NULL, graph text COLLATE "C" NOT NULL,'
    ' revision bigint NOT NULL, receipt_key text COLLATE "C" NOT NULL,'
    " digest text NOT NULL, changes integer NOT NULL, recorded boolean NOT NULL,"
    " PRIMARY KEY (scope, graph, revision), UNIQUE (scope, graph, receipt_key))"
)
REVISIONS = (
    "CREATE TABLE {schema}.graph_revisions ("
    ' scope text COLLATE "C" NOT NULL, graph text COLLATE "C" NOT NULL,'
    " revision bigint NOT NULL, ordinal integer NOT NULL,"
    ' entity text COLLATE "C" NOT NULL,'
    " kind text NOT NULL CHECK (kind IN ('node', 'edge')),"
    " operation text NOT NULL CHECK (operation IN ('put', 'delete')),"
    " version bigint NOT NULL, actor text NOT NULL, at timestamptz NOT NULL,"
    " props text NOT NULL, PRIMARY KEY (scope, graph, revision, ordinal),"
    " FOREIGN KEY (scope, graph, revision) REFERENCES {schema}.graph_commits"
    " (scope, graph, revision))"
)
REVISIONS_ENTITY = (
    "CREATE INDEX graph_revisions_entity ON {schema}.graph_revisions"
    " (scope, graph, entity, revision DESC, ordinal DESC)"
)

MIGRATION_1 = Migration(
    1,
    (
        HEADS,
        NODES,
        EDGES,
        EDGES_SOURCE,
        EDGES_TARGET,
        COMMITS,
        REVISIONS,
        REVISIONS_ENTITY,
    ),
    (
        Grant("graph_heads", ("SELECT", "INSERT", "UPDATE")),
        Grant("graph_nodes", ("SELECT", "INSERT", "UPDATE", "DELETE")),
        Grant("graph_edges", ("SELECT", "INSERT", "UPDATE", "DELETE")),
    ),
    additive=False,
    append_only=("graph_commits", "graph_revisions"),
)

COMPONENT = Component("graph", (MIGRATION_1,))

_EDGE = "id, type, source, target, props, version"
_REVISION = "revision, entity, kind, operation, version, actor, at, props"
_KEY = "scope = %s AND graph = %s"
Row = tuple[str, str, str, int, str]  # entity, kind, operation, version, props


def _node(row: Sequence[Any]) -> Node:
    return Node(row[0], row[1], json.loads(row[2]), row[3])


def _edge(row: Sequence[Any]) -> Edge:
    return Edge(row[0], row[1], row[2], row[3], json.loads(row[4]), row[5])


def _revision(row: Sequence[Any]) -> Revision:
    return Revision(
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        row[5],
        row[6].astimezone(UTC),
        json.loads(row[7]),
    )


class PostgresGraphStore:
    """`graph.Backend` over the family's connection source. A database failure is
    `unavailable`, also for a commit whose outcome is unknown: retry with the same
    `receipt_key` and the store returns the committed receipt or applies once."""

    def __init__(self, source: ConnectionSource, scope: str, graph: str) -> None:
        self._source, self._scope, self._graph = source, scope, graph
        # One writer per process: a writer waiting for the head lock holds a pool connection.
        self._writer = asyncio.Lock()

    # -- writes -------------------------------------------------------------------

    async def apply(
        self,
        changes: Sequence[Change],
        receipt_key: str,
        actor: str,
        now: datetime,
        history: bool,
    ) -> Receipt:
        digest = change_digest(changes)

        async def work(cur: AsyncCursor[Any]) -> Receipt:
            replay = await self._replay(cur, receipt_key, digest)
            if replay is not None:
                return replay
            head = await self._lock_head(cur)
            replay = await self._replay(cur, receipt_key, digest)
            if replay is not None:
                return replay
            rows = [await self._apply_one(cur, change) for change in changes]
            revision = head + 1
            await cur.execute(
                self._q(
                    "INSERT INTO {commits} (scope, graph, revision, receipt_key, digest,"
                    " changes, recorded) VALUES (%s, %s, %s, %s, %s, %s, %s)"
                ),
                (*self._key, revision, receipt_key, digest, len(changes), history),
            )
            if history:
                await cur.executemany(
                    self._q(
                        "INSERT INTO {revisions} (scope, graph, revision, ordinal,"
                        " entity, kind, operation, version, actor, at, props)"
                        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    ),
                    [
                        (*self._key, revision, n, *row[:4], actor, now, row[4])
                        for n, row in enumerate(rows)
                    ],
                )
            await cur.execute(
                self._q("UPDATE {heads} SET revision = %s WHERE " + _KEY),
                (revision, *self._key),
            )
            return Receipt(receipt_key, revision, len(changes))

        async with self._writer:
            return await self._run(work)

    async def _replay(
        self, cur: AsyncCursor[Any], receipt_key: str, digest: str
    ) -> Receipt | None:
        await cur.execute(
            self._q(
                "SELECT revision, digest, changes FROM {commits} WHERE "
                + _KEY
                + " AND receipt_key = %s"
            ),
            (*self._key, receipt_key),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        if row[1] != digest:
            raise GraphError("precondition_failed", "receipt_key")
        return Receipt(receipt_key, row[0], row[2])

    async def _lock_head(self, cur: AsyncCursor[Any]) -> int:
        lock = self._q("SELECT revision FROM {heads} WHERE " + _KEY + " FOR UPDATE")
        await cur.execute(lock, self._key)
        row = await cur.fetchone()
        if row is None:
            await cur.execute(
                self._q(
                    "INSERT INTO {heads} (scope, graph, revision) VALUES (%s, %s, 0)"
                    " ON CONFLICT DO NOTHING"
                ),
                self._key,
            )
            await cur.execute(lock, self._key)
            row = await cur.fetchone()
        if row is None:
            raise StoreUnavailable
        head: int = row[0]
        return head

    async def _apply_one(self, cur: AsyncCursor[Any], change: Change) -> Row:
        try:
            if isinstance(change, PutNode):
                return await self._put(cur, "node", change)
            if isinstance(change, PutEdge):
                return await self._put(cur, "edge", change)
            kind = "node" if isinstance(change, DeleteNode) else "edge"
            return await self._delete(cur, kind, change.id, change.expect)
        except (errors.ForeignKeyViolation, errors.RestrictViolation):
            raise GraphError(
                "precondition_failed",
                "has_edges" if isinstance(change, DeleteNode) else "endpoint",
            ) from None

    async def _put(
        self, cur: AsyncCursor[Any], kind: str, change: PutNode | PutEdge
    ) -> Row:
        props = json.dumps(dict(change.properties), sort_keys=True)
        if isinstance(change, PutEdge):
            names = "id, type, source, target, props"
            values: tuple[Any, ...] = (
                change.id,
                change.type,
                change.source,
                change.target,
                props,
            )
            assign = "type = %s, source = %s, target = %s, props = %s"
            update: tuple[Any, ...] = (
                change.type,
                change.source,
                change.target,
                props,
            )
        else:
            names = "id, type, props"
            values = (change.id, change.type, props)
            assign = "type = %s, props = %s"
            update = (change.type, props)
        slots = ", ".join(["%s"] * len(values))
        table = "{edges}" if kind == "edge" else "{nodes}"
        into = (
            f"INSERT INTO {table} (scope, graph, {names}, version)"
            f" VALUES (%s, %s, {slots}, 1)"
        )
        expect = change.expect
        if expect is None:
            text = (
                f"{into} ON CONFLICT (scope, graph, id) DO UPDATE SET {assign},"
                f" version = {table}.version + 1 RETURNING version"
            )
            args: tuple[Any, ...] = (*self._key, *values, *update)
        elif expect == 0:
            text = f"{into} ON CONFLICT DO NOTHING RETURNING version"
            args = (*self._key, *values)
        else:
            text = (
                f"UPDATE {table} SET {assign}, version = version + 1 WHERE "
                f"{_KEY} AND id = %s AND version = %s RETURNING version"
            )
            args = (*update, *self._key, change.id, expect)
        await cur.execute(self._q(text), args)
        row = await cur.fetchone()
        if row is None:
            raise GraphError("precondition_failed", "version")
        return f"{kind}:{change.id}", kind, "put", row[0], props

    async def _delete(
        self, cur: AsyncCursor[Any], kind: str, id: str, expect: int | None
    ) -> Row:
        table = "{edges}" if kind == "edge" else "{nodes}"
        await cur.execute(
            self._q(
                f"DELETE FROM {table} WHERE {_KEY} AND id = %s AND"
                " (%s::bigint IS NULL OR version = %s) RETURNING version, props"
            ),
            (*self._key, id, expect, expect),
        )
        row = await cur.fetchone()
        if row is None:
            raise GraphError(
                "precondition_failed", "missing" if expect is None else "version"
            )
        return f"{kind}:{id}", kind, "delete", row[0], row[1]

    # -- reads --------------------------------------------------------------------

    async def get_node(self, id: str) -> Node | None:
        async def work(cur: AsyncCursor[Any]) -> Node | None:
            await cur.execute(
                self._q(
                    "SELECT id, type, props, version FROM {nodes} WHERE "
                    + _KEY
                    + " AND id = %s"
                ),
                (*self._key, id),
            )
            row = await cur.fetchone()
            return None if row is None else _node(row)

        return await self._run(work)

    async def get_edge(self, id: str) -> Edge | None:
        async def work(cur: AsyncCursor[Any]) -> Edge | None:
            await cur.execute(
                self._q(f"SELECT {_EDGE} FROM {{edges}} WHERE {_KEY} AND id = %s"),
                (*self._key, id),
            )
            row = await cur.fetchone()
            return None if row is None else _edge(row)

        return await self._run(work)

    async def edges(
        self, node: str, direction: str, edge_type: str | None, limit: int
    ) -> Sequence[Edge]:
        """In id order. `both` merges the two index walks, which also folds a self-loop
        into one row, as the SQLite store returns it."""
        ends = {"out": ("source",), "in": ("target",), "both": ("source", "target")}[
            direction
        ]
        kind = "" if edge_type is None else " AND type = %s"
        one = (*self._key, node, *(() if edge_type is None else (edge_type,)), limit)
        branches = [
            f"SELECT {_EDGE} FROM {{edges}} WHERE {_KEY} AND {end} = %s{kind}"
            " ORDER BY id LIMIT %s"
            for end in ends
        ]
        if len(branches) == 1:
            text, args = branches[0], one
        else:
            text = " UNION ".join(f"({b})" for b in branches) + " ORDER BY id LIMIT %s"
            args = (*one * len(branches), limit)

        async def work(cur: AsyncCursor[Any]) -> list[Edge]:
            await cur.execute(self._q(text), args)
            return [_edge(r) for r in await cur.fetchall()]

        return await self._run(work)

    async def history(self, entity: str, limit: int) -> Sequence[Revision]:
        async def work(cur: AsyncCursor[Any]) -> list[Revision]:
            await cur.execute(
                self._q(
                    f"SELECT {_REVISION} FROM {{revisions}} WHERE {_KEY} AND entity = %s"
                    " ORDER BY revision DESC, ordinal DESC LIMIT %s"
                ),
                (*self._key, entity, limit),
            )
            return [_revision(r) for r in await cur.fetchall()]

        return await self._run(work)

    async def feed(self, after: int, limit: int) -> Sequence[Revision]:
        """Whole commits only: `limit` counts commits, so a resume never splits one. Commits
        written while history was off are skipped."""

        async def work(cur: AsyncCursor[Any]) -> list[Revision]:
            await cur.execute(
                self._q(
                    "WITH page AS (SELECT revision FROM {commits} WHERE "
                    + _KEY
                    + " AND revision > %s AND recorded ORDER BY revision LIMIT %s)"
                    " SELECT r.revision, r.entity, r.kind, r.operation, r.version,"
                    " r.actor, r.at, r.props FROM {revisions} r JOIN page USING"
                    " (revision) WHERE r.scope = %s AND r.graph = %s"
                    " ORDER BY r.revision, r.ordinal"
                ),
                (*self._key, after, limit, *self._key),
            )
            return [_revision(r) for r in await cur.fetchall()]

        return await self._run(work)

    # -- plumbing -----------------------------------------------------------------

    @property
    def _key(self) -> tuple[str, str]:
        return self._scope, self._graph

    def _q(self, text: str) -> sql.Composed:
        """Statements are this module's fixed fragments; names and values are never
        interpolated, only the schema's tables."""
        schema = sql.Identifier(self._source.settings.schema)
        tables = {
            name: sql.SQL("{}.{}").format(schema, sql.Identifier(f"graph_{name}"))
            for name in ("heads", "nodes", "edges", "commits", "revisions")
        }
        return sql.SQL(cast("LiteralString", text)).format(**tables)

    async def _run(self, work: Callable[[AsyncCursor[Any]], Awaitable[T]]) -> T:
        try:
            return await self._source.run(work)
        except StoreUnavailable:
            raise GraphError("unavailable") from None


__all__ = ["COMPONENT", "PostgresGraphStore"]
