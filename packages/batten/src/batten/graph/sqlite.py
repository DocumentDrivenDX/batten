"""Durable graph store in one SQLite file (standard library, WAL).

Every write is one immediate transaction, so a commit is all or nothing and safe across
processes on one machine. It is not a network database and not the Truss provider.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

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
)

T = TypeVar("T")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY, type TEXT NOT NULL, props TEXT NOT NULL, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS edges (
  id TEXT PRIMARY KEY, type TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL,
  props TEXT NOT NULL, version INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS edges_source ON edges (source);
CREATE INDEX IF NOT EXISTS edges_target ON edges (target);
CREATE TABLE IF NOT EXISTS commits (
  revision INTEGER PRIMARY KEY AUTOINCREMENT, receipt_key TEXT NOT NULL UNIQUE,
  digest TEXT NOT NULL, changes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS revisions (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, revision INTEGER NOT NULL, entity TEXT NOT NULL,
  kind TEXT NOT NULL, operation TEXT NOT NULL, version INTEGER NOT NULL,
  actor TEXT NOT NULL, at TEXT NOT NULL, props TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS revisions_entity ON revisions (entity, seq);
"""
_EDGE = "id, type, source, target, props, version"


def _node(row: Sequence[object]) -> Node:
    return Node(str(row[0]), str(row[1]), json.loads(str(row[2])), int(str(row[3])))


def _edge(row: Sequence[object]) -> Edge:
    return Edge(
        str(row[0]),
        str(row[1]),
        str(row[2]),
        str(row[3]),
        json.loads(str(row[4])),
        int(str(row[5])),
    )


def _revision(row: Sequence[object]) -> Revision:
    return Revision(
        int(str(row[0])),
        str(row[1]),
        str(row[2]),
        str(row[3]),
        int(str(row[4])),
        str(row[5]),
        datetime.fromisoformat(str(row[6])),
        json.loads(str(row[7])),
    )


def _digest(changes: Sequence[Change]) -> str:
    text = json.dumps(
        [[type(c).__name__, asdict(c)] for c in changes], sort_keys=True, default=str
    )
    return hashlib.sha256(text.encode()).hexdigest()


def _check(current: int | None, expect: int | None) -> None:
    if expect is not None and (current or 0) != expect:
        raise GraphError("precondition_failed", "version")


def _same_type(row: Sequence[object] | None, kind: str) -> None:
    """A node or edge keeps the type it was created with."""
    if row is not None and row[1] != kind:
        raise GraphError("precondition_failed", "type")


class SqliteGraphStore:
    def __init__(self, path: Path) -> None:
        self._path, self._ready = path, False

    def _connect(self) -> sqlite3.Connection:
        if not self._ready:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, isolation_level=None)) as first:
                first.executescript(_SCHEMA)
            self._ready = True
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def _write(self, work: Callable[[sqlite3.Connection], T]) -> T:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                result = work(db)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result

    def _read(self, work: Callable[[sqlite3.Connection], T]) -> T:
        with closing(self._connect()) as db:
            return work(db)

    async def apply(
        self,
        changes: Sequence[Change],
        receipt_key: str,
        actor: str,
        now: datetime,
        history: bool,
    ) -> Receipt:
        digest = _digest(changes)

        def work(db: sqlite3.Connection) -> Receipt:
            row = db.execute(
                "SELECT revision, digest, changes FROM commits WHERE receipt_key = ?",
                (receipt_key,),
            ).fetchone()
            if row is not None:
                if row[1] != digest:
                    raise GraphError("precondition_failed", "receipt_key")
                return Receipt(receipt_key, row[0], row[2])
            revision = db.execute(
                "INSERT INTO commits (receipt_key, digest, changes) VALUES (?, ?, ?)",
                (receipt_key, digest, len(changes)),
            ).lastrowid
            assert revision is not None
            stamp = now.astimezone(UTC).isoformat()
            for change in changes:
                entity, kind, op, version, props = _apply_one(db, change)
                if history:
                    db.execute(
                        "INSERT INTO revisions (revision, entity, kind, operation, "
                        "version, actor, at, props) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (revision, entity, kind, op, version, actor, stamp, props),
                    )
            return Receipt(receipt_key, revision, len(changes))

        return await asyncio.to_thread(self._write, work)

    async def get_node(self, id: str) -> Node | None:
        def work(db: sqlite3.Connection) -> Node | None:
            row = db.execute(
                "SELECT id, type, props, version FROM nodes WHERE id = ?", (id,)
            ).fetchone()
            return None if row is None else _node(row)

        return await asyncio.to_thread(self._read, work)

    async def get_edge(self, id: str) -> Edge | None:
        def work(db: sqlite3.Connection) -> Edge | None:
            row = db.execute(
                f"SELECT {_EDGE} FROM edges WHERE id = ?", (id,)
            ).fetchone()
            return None if row is None else _edge(row)

        return await asyncio.to_thread(self._read, work)

    async def edges(
        self, node: str, direction: str, edge_type: str | None, limit: int
    ) -> Sequence[Edge]:
        match = {
            "out": "source = ?",
            "in": "target = ?",
            "both": "(source = ? OR target = ?)",
        }[direction]
        args: list[object] = [node] * (2 if direction == "both" else 1)
        kind = ""
        if edge_type is not None:
            kind, args = " AND type = ?", [*args, edge_type]

        def work(db: sqlite3.Connection) -> list[Edge]:
            rows = db.execute(
                f"SELECT {_EDGE} FROM edges WHERE {match}{kind} ORDER BY id LIMIT ?",
                (*args, limit),
            ).fetchall()
            return [_edge(r) for r in rows]

        return await asyncio.to_thread(self._read, work)

    async def history(self, entity: str, limit: int) -> Sequence[Revision]:
        def work(db: sqlite3.Connection) -> list[Revision]:
            rows = db.execute(
                "SELECT revision, entity, kind, operation, version, actor, at, props "
                "FROM revisions WHERE entity = ? ORDER BY seq DESC LIMIT ?",
                (entity, limit),
            ).fetchall()
            return [_revision(r) for r in rows]

        return await asyncio.to_thread(self._read, work)

    async def feed(self, after: int, limit: int) -> Sequence[Revision]:
        """Whole commits only: `limit` counts commits, so a resume never splits one."""

        def work(db: sqlite3.Connection) -> list[Revision]:
            rows = db.execute(
                "SELECT revision, entity, kind, operation, version, actor, at, props "
                "FROM revisions WHERE revision IN (SELECT DISTINCT revision FROM "
                "revisions WHERE revision > ? ORDER BY revision LIMIT ?) ORDER BY seq",
                (after, limit),
            ).fetchall()
            return [_revision(r) for r in rows]

        return await asyncio.to_thread(self._read, work)


def _apply_one(
    db: sqlite3.Connection, change: Change
) -> tuple[str, str, str, int, str]:
    """Apply one change; return entity, kind, operation, new version, properties JSON."""
    if isinstance(change, PutNode):
        return _put_node(db, change)
    if isinstance(change, PutEdge):
        return _put_edge(db, change)
    if isinstance(change, DeleteNode):
        return _delete(db, "nodes", "node", change.id, change.expect)
    return _delete(db, "edges", "edge", change.id, change.expect)


def _put_node(
    db: sqlite3.Connection, change: PutNode
) -> tuple[str, str, str, int, str]:
    row = db.execute(
        "SELECT version, type FROM nodes WHERE id = ?", (change.id,)
    ).fetchone()
    _check(None if row is None else row[0], change.expect)
    _same_type(row, change.type)
    version = 1 if row is None else row[0] + 1
    props = json.dumps(dict(change.properties), sort_keys=True)
    db.execute(
        "INSERT INTO nodes (id, type, props, version) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (id) DO UPDATE SET type = ?, props = ?, version = ?",
        (change.id, change.type, props, version, change.type, props, version),
    )
    return f"node:{change.id}", "node", "put", version, props


def _put_edge(
    db: sqlite3.Connection, change: PutEdge
) -> tuple[str, str, str, int, str]:
    row = db.execute(
        "SELECT version, type FROM edges WHERE id = ?", (change.id,)
    ).fetchone()
    _check(None if row is None else row[0], change.expect)
    _same_type(row, change.type)
    for end in (change.source, change.target):
        if db.execute("SELECT 1 FROM nodes WHERE id = ?", (end,)).fetchone() is None:
            raise GraphError("precondition_failed", "endpoint")
    version = 1 if row is None else row[0] + 1
    props = json.dumps(dict(change.properties), sort_keys=True)
    db.execute(
        "INSERT INTO edges (id, type, source, target, props, version) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET type = ?, "
        "source = ?, target = ?, props = ?, version = ?",
        (
            change.id,
            change.type,
            change.source,
            change.target,
            props,
            version,
            change.type,
            change.source,
            change.target,
            props,
            version,
        ),
    )
    return f"edge:{change.id}", "edge", "put", version, props


def _delete(
    db: sqlite3.Connection, table: str, kind: str, id: str, expect: int | None
) -> tuple[str, str, str, int, str]:
    row = db.execute(
        f"SELECT version, props FROM {table} WHERE id = ?", (id,)
    ).fetchone()
    _check(None if row is None else row[0], expect)
    if row is None:
        raise GraphError("precondition_failed", "missing")
    if (
        kind == "node"
        and db.execute(
            "SELECT 1 FROM edges WHERE source = ? OR target = ?", (id, id)
        ).fetchone()
    ):
        raise GraphError("precondition_failed", "has_edges")
    db.execute(f"DELETE FROM {table} WHERE id = ?", (id,))
    return f"{kind}:{id}", kind, "delete", row[0], row[1]


__all__ = ["SqliteGraphStore"]
