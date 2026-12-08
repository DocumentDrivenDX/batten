"""A SQLite ledger for deployment requests and receipts."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from batten.platform import Receipt


class SqliteLedger:
    """Request-to-plan identity is committed before the first native effect; receipts are
    append-only, so reconciliation adds a receipt and never rewrites one."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        if not self._ready:
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests (request_id TEXT PRIMARY KEY, plan TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS receipts (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                " receipt_id TEXT UNIQUE NOT NULL, request_id TEXT NOT NULL, body TEXT NOT NULL,"
                " manifest TEXT NOT NULL DEFAULT '', environment TEXT NOT NULL DEFAULT '')"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS leases (scope TEXT PRIMARY KEY,"
                " holder TEXT NOT NULL, expires REAL NOT NULL)"
            )
            self._ready = True
        return db

    async def find(self, request_id: str) -> tuple[str, Receipt | None] | None:
        def work() -> tuple[str, Receipt | None] | None:
            with closing(self._connect()) as db:
                row = db.execute(
                    "SELECT plan FROM requests WHERE request_id = ?", (request_id,)
                ).fetchone()
                if row is None:
                    return None
                last = db.execute(
                    "SELECT body FROM receipts WHERE request_id = ? ORDER BY seq DESC LIMIT 1",
                    (request_id,),
                ).fetchone()
                return row[0], (Receipt(**json.loads(last[0])) if last else None)

        return await asyncio.to_thread(work)

    async def claim(self, request_id: str, plan: str) -> bool:
        def work() -> bool:
            with closing(self._connect()) as db:
                made = db.execute(
                    "INSERT OR IGNORE INTO requests (request_id, plan) VALUES (?, ?)",
                    (request_id, plan),
                )
                return made.rowcount == 1

        return await asyncio.to_thread(work)

    async def latest(self, manifest: str, environment: str) -> Receipt | None:
        def work() -> Receipt | None:
            with closing(self._connect()) as db:
                row = db.execute(
                    "SELECT body FROM receipts WHERE manifest = ? AND environment = ?"
                    " ORDER BY seq DESC LIMIT 1",
                    (manifest, environment),
                ).fetchone()
                return Receipt(**json.loads(row[0])) if row else None

        return await asyncio.to_thread(work)

    async def lease(self, scope: str, holder: str, seconds: float) -> bool:
        def work() -> bool:
            with closing(self._connect()) as db:
                now = time.time()
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT holder, expires FROM leases WHERE scope = ?", (scope,)
                ).fetchone()
                free = row is None or row[0] == holder or row[1] <= now
                if free:
                    db.execute(
                        "INSERT OR REPLACE INTO leases (scope, holder, expires)"
                        " VALUES (?, ?, ?)",
                        (scope, holder, now + seconds),
                    )
                db.execute("COMMIT")
                return free

        return await asyncio.to_thread(work)

    async def release(self, scope: str, holder: str) -> None:
        def work() -> None:
            with closing(self._connect()) as db:
                db.execute(
                    "DELETE FROM leases WHERE scope = ? AND holder = ?", (scope, holder)
                )

        await asyncio.to_thread(work)

    async def settle(self, receipt: Receipt) -> None:
        def work() -> None:
            body = json.dumps({**receipt.__dict__, "mac": receipt.mac})
            with closing(self._connect()) as db:
                db.execute(
                    "INSERT OR IGNORE INTO receipts (receipt_id, request_id, body,"
                    " manifest, environment) VALUES (?, ?, ?, ?, ?)",
                    (
                        receipt.receipt_id,
                        receipt.operation_id,
                        body,
                        receipt.manifest,
                        receipt.environment,
                    ),
                )

        await asyncio.to_thread(work)


__all__ = ["SqliteLedger"]
