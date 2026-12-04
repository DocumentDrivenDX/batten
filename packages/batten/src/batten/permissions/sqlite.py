"""A SQLite event log for the permission ledger."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from batten.permissions import Event, PermissionsError

COLUMNS = "seq, at, kind, subject, actor, body, previous_hash, hash"


class SqliteEventStore:
    """Writes are `BEGIN IMMEDIATE` with a check of the last `seq`, so two writers cannot
    both extend the same history. A database failure is `ledger_unavailable`."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        if not self._ready:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, at TEXT NOT NULL,"
                " kind TEXT NOT NULL, subject TEXT NOT NULL, actor TEXT NOT NULL,"
                " body TEXT NOT NULL, previous_hash TEXT NOT NULL, hash TEXT NOT NULL)"
            )
            self._ready = True
        return db

    async def read(self, after: int, limit: int) -> Sequence[Event]:
        def work() -> list[Event]:
            with closing(self._connect()) as db:
                rows = db.execute(
                    f"SELECT {COLUMNS} FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                    (after, limit),
                ).fetchall()
            return [
                Event(r[0], r[1], r[2], r[3], r[4], json.loads(r[5]), r[6], r[7])
                for r in rows
            ]

        try:
            return await asyncio.to_thread(work)
        except sqlite3.Error:
            raise PermissionsError("ledger_unavailable") from None

    async def append(self, expected: int, events: Sequence[Event]) -> None:
        def work() -> None:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    last = db.execute(
                        "SELECT COALESCE(MAX(seq), 0) FROM events"
                    ).fetchone()[0]
                    if last != expected:
                        raise PermissionsError("approval_conflict")
                    for e in events:
                        db.execute(
                            f"INSERT INTO events ({COLUMNS}) VALUES (?,?,?,?,?,?,?,?)",
                            (
                                e.seq,
                                e.at,
                                e.kind,
                                e.subject,
                                e.actor,
                                json.dumps(e.body, sort_keys=True),
                                e.previous_hash,
                                e.hash,
                            ),
                        )
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                db.execute("COMMIT")

        try:
            await asyncio.to_thread(work)
        except sqlite3.Error:
            raise PermissionsError("ledger_unavailable") from None


__all__ = ["SqliteEventStore"]
