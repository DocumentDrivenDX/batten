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
from collections import Counter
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
    words,
)

__all__ = ["SqliteVectorStore"]
T = TypeVar("T")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  collection TEXT NOT NULL, id TEXT NOT NULL, vector TEXT NOT NULL,
  fields TEXT NOT NULL, readers TEXT NOT NULL, words TEXT,
  PRIMARY KEY (collection, id));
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


def keyword_score(held: Sequence[str], terms: Sequence[str]) -> float:
    """How often the terms occur, damped by length; 0.0 unless every term is present. It
    uses nothing about other items."""
    counts = Counter(held)
    if not all(counts[term] for term in terms):
        return 0.0
    return sum(counts[term] for term in terms) / (1 + math.log(len(held)))


class SqliteVectorStore:
    def __init__(self, path: Path) -> None:
        self._path, self._ready = path, False

    def _connect(self) -> sqlite3.Connection:
        if not self._ready:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, isolation_level=None)) as first:
                first.executescript(_SCHEMA)
                first.execute("BEGIN IMMEDIATE")  # a file from before `words` gains it
                if "words" not in {
                    row[1] for row in first.execute("PRAGMA table_info(items)")
                }:
                    first.execute("ALTER TABLE items ADD COLUMN words TEXT")
                first.execute("COMMIT")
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
                    "INSERT INTO items (collection, id, vector, fields, readers, words) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (collection, id) DO UPDATE "
                    "SET vector = excluded.vector, fields = excluded.fields, "
                    "readers = excluded.readers, words = excluded.words",
                    (
                        spec.id,
                        item.id,
                        json.dumps(list(item.vector)),
                        json.dumps(dict(item.fields), sort_keys=True),
                        json.dumps(list(item.readers)),
                        None if item.text is None else " ".join(words(item.text)),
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

    @staticmethod
    def _rank(
        rows: Sequence[tuple[str, str, str, str]],
        k: int,
        fields: Mapping[str, Scalar],
        subject: str,
        score_of: Callable[[str], float | None],
    ) -> list[Match]:
        """Rank `(id, scored, fields, readers)` rows the caller may read."""
        found = []
        for ident, scored, raw, readers in rows:
            held = json.loads(raw)
            if not can_read(json.loads(readers), subject):
                continue
            if not all(same(held.get(key), value) for key, value in fields.items()):
                continue
            value = score_of(scored)
            if value is not None:
                found.append(Match(ident, value, held))
        found.sort(key=lambda m: (-m.score, m.id))
        return found[:k]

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
            return self._rank(
                rows,
                k,
                fields,
                subject,
                lambda held: score(spec.metric, vector, json.loads(held)),
            )

        return await asyncio.to_thread(self._read, work)

    async def search(
        self,
        spec: CollectionSpec,
        terms: tuple[str, ...],
        k: int,
        fields: Mapping[str, Scalar],
        subject: str,
    ) -> Sequence[Match]:
        def work(db: sqlite3.Connection) -> list[Match]:
            rows = db.execute(
                "SELECT id, words, fields, readers FROM items"
                " WHERE collection = ? AND words IS NOT NULL",
                (spec.id,),
            ).fetchall()
            return self._rank(
                rows,
                k,
                fields,
                subject,
                lambda held: keyword_score(held.split(), terms) or None,
            )

        return await asyncio.to_thread(self._read, work)
