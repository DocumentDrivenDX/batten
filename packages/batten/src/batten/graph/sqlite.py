"""Durable graph store in one SQLite file (standard library, WAL).

Every write is one immediate transaction, so a commit is all or nothing and safe across
processes on one machine. It is the local provider of the same contract as Truss: it is not
a network database."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from batten.graph import (
    Change,
    DeleteNode,
    Edge,
    EdgePage,
    Expect,
    FeedPage,
    GraphError,
    HistoryPage,
    Node,
    PutEdge,
    PutNode,
    Receipt,
    Ref,
    Result,
    Revision,
    Transaction,
)

T = TypeVar("T")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
  type TEXT NOT NULL, id TEXT NOT NULL, props TEXT NOT NULL, version INTEGER NOT NULL,
  PRIMARY KEY (type, id));
CREATE TABLE IF NOT EXISTS edges (
  type TEXT NOT NULL, id TEXT NOT NULL, st TEXT NOT NULL, si TEXT NOT NULL,
  tt TEXT NOT NULL, ti TEXT NOT NULL, props TEXT NOT NULL, version INTEGER NOT NULL,
  PRIMARY KEY (type, id));
CREATE INDEX IF NOT EXISTS edges_source ON edges (st, si);
CREATE INDEX IF NOT EXISTS edges_target ON edges (tt, ti);
CREATE TABLE IF NOT EXISTS commits (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL UNIQUE,
  digest TEXT NOT NULL, result TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS revisions (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, commit_seq INTEGER NOT NULL,
  type TEXT NOT NULL, id TEXT NOT NULL, operation TEXT NOT NULL, version INTEGER NOT NULL,
  actor TEXT NOT NULL, at TEXT NOT NULL, props TEXT NOT NULL,
  st TEXT, si TEXT, tt TEXT, ti TEXT);
CREATE INDEX IF NOT EXISTS revisions_entity ON revisions (type, id, seq);
CREATE INDEX IF NOT EXISTS revisions_commit ON revisions (commit_seq);
"""
_EDGE = "type, id, st, si, tt, ti, props, version"
_REVISION = "commit_seq, type, id, operation, version, actor, at, props, st, si, tt, ti"


def _node(row: Sequence[Any]) -> Node:
    return Node(row[0], row[1], json.loads(row[2]), row[3])


def _edge(row: Sequence[Any]) -> Edge:
    return Edge(
        row[0],
        row[1],
        Ref(row[2], row[3]),
        Ref(row[4], row[5]),
        json.loads(row[6]),
        row[7],
    )


def _revision(row: Sequence[Any]) -> Revision:
    return Revision(
        Ref(row[1], row[2]),
        row[4],
        row[3],
        json.loads(row[7]),
        row[5],
        datetime.fromisoformat(row[6]),
        None if row[8] is None else Ref(row[8], row[9]),
        None if row[10] is None else Ref(row[10], row[11]),
    )


def _digest(changes: Sequence[Change]) -> str:
    text = json.dumps(
        [[type(c).__name__, c] for c in changes], sort_keys=True, default=_plain
    )
    return hashlib.sha256(text.encode()).hexdigest()


def _plain(value: Any) -> Any:
    return {k: v for k, v in vars(value).items()}


def _position(seq: int) -> str:
    return f"s{seq}"


def _seq(position: str | None) -> int:
    if position is None:
        return 0
    if not position.startswith("s") or not position[1:].isdigit():
        raise GraphError("invalid_request", "after")
    return int(position[1:])


def _check(row: Sequence[Any] | None, expect: Expect, version: int | None) -> None:
    if expect.kind == "absent" and row is not None:
        raise GraphError("precondition_failed", "key_exists")
    if expect.kind == "version":
        if row is None:
            raise GraphError("precondition_failed", "not_found")
        if version != expect.version:
            raise GraphError("precondition_failed", "version")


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
        self, changes: Sequence[Change], request_id: str, actor: str, now: datetime
    ) -> Receipt:
        digest = _digest(changes)

        def work(db: sqlite3.Connection) -> Receipt:
            row = db.execute(
                "SELECT digest, result, seq FROM commits WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is not None:
                if row[0] != digest:
                    raise GraphError("precondition_failed", "request_conflict")
                return _receipt(request_id, json.loads(row[1]), True, row[2])
            seq = db.execute(
                "INSERT INTO commits (request_id, digest) VALUES (?, ?)",
                (request_id, digest),
            ).lastrowid
            assert seq is not None
            stamp = now.astimezone(UTC).isoformat()
            results = []
            for change in changes:
                done = _apply_one(db, change)
                results.append([done[0], done[1], done[2], done[3]])
                if done[2] != "unchanged":
                    db.execute(
                        f"INSERT INTO revisions ({_REVISION}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            seq,
                            done[0],
                            done[1],
                            done[4],
                            done[3],
                            actor,
                            stamp,
                            *done[5:],
                        ),
                    )
            db.execute(
                "UPDATE commits SET result = ? WHERE seq = ?",
                (json.dumps(results), seq),
            )
            return _receipt(request_id, results, False, seq)

        return await asyncio.to_thread(self._write, work)

    async def get_node(self, ref: Ref) -> Node | None:
        def work(db: sqlite3.Connection) -> Node | None:
            row = db.execute(
                "SELECT type, id, props, version FROM nodes WHERE type = ? AND id = ?",
                (ref.type, ref.id),
            ).fetchone()
            return None if row is None else _node(row)

        return await asyncio.to_thread(self._read, work)

    async def get_edge(self, ref: Ref) -> Edge | None:
        def work(db: sqlite3.Connection) -> Edge | None:
            row = db.execute(
                f"SELECT {_EDGE} FROM edges WHERE type = ? AND id = ?",
                (ref.type, ref.id),
            ).fetchone()
            return None if row is None else _edge(row)

        return await asyncio.to_thread(self._read, work)

    async def edges(
        self,
        node: Ref,
        direction: str,
        edge_type: str | None,
        limit: int,
        after: str | None,
    ) -> EdgePage:
        match = {
            "out": "(st = ? AND si = ?)",
            "in": "(tt = ? AND ti = ?)",
            "both": "((st = ? AND si = ?) OR (tt = ? AND ti = ?))",
        }[direction]
        args: list[Any] = [node.type, node.id] * (2 if direction == "both" else 1)
        where = match
        if edge_type is not None:
            where, args = f"{where} AND type = ?", [*args, edge_type]
        if after is not None:
            kind, _, ident = after.partition(":")
            where += " AND (type > ? OR (type = ? AND id > ?))"
            args += [kind, kind, ident]

        def work(db: sqlite3.Connection) -> EdgePage:
            rows = db.execute(
                f"SELECT {_EDGE} FROM edges WHERE {where} ORDER BY type, id LIMIT ?",
                (*args, limit + 1),
            ).fetchall()
            page = tuple(_edge(r) for r in rows[:limit])
            more = len(rows) > limit
            return EdgePage(page, f"{page[-1].type}:{page[-1].id}" if more else None)

        return await asyncio.to_thread(self._read, work)

    async def history(self, ref: Ref, limit: int, after: str | None) -> HistoryPage:
        if after is not None and not after.isdigit():
            raise GraphError("invalid_request", "after")
        below = int(after) if after is not None else 2**62

        def work(db: sqlite3.Connection) -> HistoryPage:
            rows = db.execute(
                f"SELECT {_REVISION} FROM revisions WHERE type = ? AND id = ? "
                "AND version < ? ORDER BY seq DESC LIMIT ?",
                (ref.type, ref.id, below, limit + 1),
            ).fetchall()
            page = tuple(_revision(r) for r in rows[:limit])
            more = len(rows) > limit
            return HistoryPage(page, str(page[-1].version) if more else None)

        return await asyncio.to_thread(self._read, work)

    async def feed(self, after: str | None, limit: int) -> FeedPage:
        """Whole commits only: `limit` counts commits, so a resume never splits one."""
        start = _seq(after)

        def work(db: sqlite3.Connection) -> FeedPage:
            seqs = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT commit_seq FROM revisions WHERE commit_seq > ? "
                    "ORDER BY commit_seq LIMIT ?",
                    (start, limit),
                )
            ]
            groups: dict[int, list[Revision]] = {s: [] for s in seqs}
            if seqs:
                marks = ",".join("?" * len(seqs))
                for row in db.execute(
                    f"SELECT {_REVISION} FROM revisions WHERE commit_seq IN ({marks}) "
                    "ORDER BY seq",
                    seqs,
                ):
                    groups[row[0]].append(_revision(row))
            done = tuple(Transaction(_position(s), tuple(groups[s])) for s in seqs)
            return FeedPage(done, _position(seqs[-1] if seqs else start))

        return await asyncio.to_thread(self._read, work)


def _receipt(
    request_id: str, results: list[list[Any]], replayed: bool, seq: int
) -> Receipt:
    return Receipt(
        request_id,
        tuple(Result(Ref(r[0], r[1]), r[2], r[3]) for r in results),
        replayed,
        str(seq) if any(r[2] != "unchanged" for r in results) else "",
    )


def _apply_one(db: sqlite3.Connection, change: Change) -> tuple[Any, ...]:
    """Apply one change; return type, id, outcome, version, revision operation, properties
    JSON and the endpoints (four values, None for a node)."""
    if isinstance(change, PutNode):
        return _put_node(db, change)
    if isinstance(change, PutEdge):
        return _put_edge(db, change)
    if isinstance(change, DeleteNode):
        return _delete(db, "nodes", change.type, change.id, change.expect)
    return _delete(db, "edges", change.type, change.id, change.expect)


def _put_node(db: sqlite3.Connection, change: PutNode) -> tuple[Any, ...]:
    row = db.execute(
        "SELECT props, version FROM nodes WHERE type = ? AND id = ?",
        (change.type, change.id),
    ).fetchone()
    _check(row, change.expect, None if row is None else row[1])
    props = json.dumps(_present(change.properties), sort_keys=True)
    ends = (None, None, None, None)
    if row is not None and row[0] == props:
        return (change.type, change.id, "unchanged", row[1], "", props, *ends)
    version = 1 if row is None else row[1] + 1
    db.execute(
        "INSERT INTO nodes (type, id, props, version) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (type, id) DO UPDATE SET props = ?, version = ?",
        (change.type, change.id, props, version, props, version),
    )
    operation = "create" if row is None else "update"
    outcome = "created" if row is None else "changed"
    return (change.type, change.id, outcome, version, operation, props, *ends)


def _put_edge(db: sqlite3.Connection, change: PutEdge) -> tuple[Any, ...]:
    row = db.execute(
        "SELECT props, version, st, si, tt, ti FROM edges WHERE type = ? AND id = ?",
        (change.type, change.id),
    ).fetchone()
    _check(row, change.expect, None if row is None else row[1])
    for end in (change.source, change.target):
        found = db.execute(
            "SELECT 1 FROM nodes WHERE type = ? AND id = ?", (end.type, end.id)
        ).fetchone()
        if found is None:
            raise GraphError("precondition_failed", "endpoint")
    props = json.dumps(_present(change.properties), sort_keys=True)
    ends = (change.source.type, change.source.id, change.target.type, change.target.id)
    if row is not None and (row[0], *row[2:]) == (props, *ends):
        return (change.type, change.id, "unchanged", row[1], "", props, *ends)
    version = 1 if row is None else row[1] + 1
    db.execute(
        "INSERT INTO edges (type, id, st, si, tt, ti, props, version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (type, id) DO UPDATE SET "
        "st = ?, si = ?, tt = ?, ti = ?, props = ?, version = ?",
        (change.type, change.id, *ends, props, version, *ends, props, version),
    )
    operation = "create" if row is None else "update"
    outcome = "created" if row is None else "changed"
    return (change.type, change.id, outcome, version, operation, props, *ends)


def _delete(
    db: sqlite3.Connection, table: str, kind: str, id: str, expect: Expect
) -> tuple[Any, ...]:
    ends: tuple[Any, ...] = (None, None, None, None)
    columns = "props, version" + (", st, si, tt, ti" if table == "edges" else "")
    row = db.execute(
        f"SELECT {columns} FROM {table} WHERE type = ? AND id = ?", (kind, id)
    ).fetchone()
    if row is None:
        raise GraphError("precondition_failed", "not_found")
    _check(row, expect, row[1])
    if table == "edges":
        ends = tuple(row[2:6])
    elif db.execute(
        "SELECT 1 FROM edges WHERE (st = ? AND si = ?) OR (tt = ? AND ti = ?)",
        (kind, id, kind, id),
    ).fetchone():
        raise GraphError("precondition_failed", "has_edges")
    db.execute(f"DELETE FROM {table} WHERE type = ? AND id = ?", (kind, id))
    return (kind, id, "deleted", row[1] + 1, "delete", row[0], *ends)


def _present(properties: Any) -> dict[str, object]:
    """A property given as None is absent."""
    return {k: v for k, v in properties.items() if v is not None}


__all__ = ["SqliteGraphStore"]
