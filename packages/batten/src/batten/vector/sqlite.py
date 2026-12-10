"""Vector store in one SQLite file with exact (brute-force) ranking.

Every query scans the collection, so it suits local use and small corpora, not millions of
items. Writes are immediate transactions and safe across processes on one machine. The
shared, durable provider is `batten.postgres.vector`.
"""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import TypeVar

from batten.vector import (
    CollectionSpec,
    Item,
    Match,
    Scalar,
    VectorError,
    can_read,
)

__all__ = ["SqliteVectorStore"]
T = TypeVar("T")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  collection TEXT NOT NULL, id TEXT NOT NULL, vector TEXT NOT NULL,
  fields TEXT NOT NULL, readers TEXT NOT NULL, PRIMARY KEY (collection, id));
"""


def score(metric: str, a: Sequence[float], b: Sequence[float]) -> float:
    """Higher is better for every metric: cosine similarity, dot product, or minus L2."""
    if metric == "l2":
        return -math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    if metric == "dot":
        return dot
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def same(held: object, wanted: Scalar) -> bool:
    """Filter equality as the other providers define it: a boolean matches only a boolean,
    numbers compare by value, and null matches an explicit null or a missing field."""
    if isinstance(held, bool) or isinstance(wanted, bool):
        return isinstance(held, bool) and isinstance(wanted, bool) and held == wanted
    return bool(held == wanted)


class SqliteVectorStore:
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

    async def upsert(
        self, spec: CollectionSpec, items: Sequence[Item], subject: str
    ) -> int:
        def work(db: sqlite3.Connection) -> int:
            for item in items:
                row = db.execute(
                    "SELECT readers FROM items WHERE collection = ? AND id = ?",
                    (spec.id, item.id),
                ).fetchone()
                if row is not None and not can_read(json.loads(row[0]), subject):
                    raise VectorError("permission_denied", "item")
            for item in items:
                db.execute(
                    "INSERT INTO items (collection, id, vector, fields, readers) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT (collection, id) DO UPDATE "
                    "SET vector = excluded.vector, fields = excluded.fields, "
                    "readers = excluded.readers",
                    (
                        spec.id,
                        item.id,
                        json.dumps(list(item.vector)),
                        json.dumps(dict(item.fields), sort_keys=True),
                        json.dumps(list(item.readers)),
                    ),
                )
            return len(items)

        return await asyncio.to_thread(self._write, work)

    async def delete(
        self, spec: CollectionSpec, ids: Sequence[str], subject: str
    ) -> int:
        def work(db: sqlite3.Connection) -> int:
            removed = 0
            for ident in ids:
                row = db.execute(
                    "SELECT readers FROM items WHERE collection = ? AND id = ?",
                    (spec.id, ident),
                ).fetchone()
                if row is None:
                    continue
                if not can_read(json.loads(row[0]), subject):
                    raise VectorError("permission_denied", "item")
                db.execute(
                    "DELETE FROM items WHERE collection = ? AND id = ?",
                    (spec.id, ident),
                )
                removed += 1
            return removed

        return await asyncio.to_thread(self._write, work)

    async def query(
        self,
        spec: CollectionSpec,
        vector: tuple[float, ...],
        k: int,
        fields: Mapping[str, Scalar],
        subject: str,
    ) -> Sequence[Match]:
        def work(db: sqlite3.Connection) -> list[Match]:
            rows = db.execute(
                "SELECT id, vector, fields, readers FROM items WHERE collection = ?",
                (spec.id,),
            ).fetchall()
            found = []
            for ident, stored, raw, readers in rows:
                held = json.loads(raw)
                if not can_read(json.loads(readers), subject):
                    continue
                if not all(same(held.get(key), value) for key, value in fields.items()):
                    continue
                found.append(
                    Match(ident, score(spec.metric, vector, json.loads(stored)), held)
                )
            found.sort(key=lambda m: (-m.score, m.id))
            return found[:k]

        return await asyncio.to_thread(self._read, work)
