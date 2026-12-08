"""A SQLite store for binding revisions."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import TypeVar

from batten.services import ServiceBinding, ServicesError, check_binding

T = TypeVar("T")
_COLUMNS = (
    "id, binding_id, requirement_revision, export_revision, deployment_revision,"
    " resource_binding, evidence_artifact_id, evidence_sha256"
)


class SqliteBindingStore:
    def __init__(self, path: Path, timeout: float = 30) -> None:
        self._path, self._timeout = path, timeout
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=self._timeout, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        if not self._ready:
            db.execute(
                f"CREATE TABLE IF NOT EXISTS bindings ({_COLUMNS.replace(',', ' TEXT NOT NULL,')}"
                " TEXT NOT NULL, PRIMARY KEY (id))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS active (requirement TEXT PRIMARY KEY,"
                " binding TEXT NOT NULL, by TEXT NOT NULL)"
            )
            self._ready = True
        return db

    async def _run(self, work: Callable[[sqlite3.Connection], T]) -> T:
        def call() -> T:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    result = work(db)
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                db.execute("COMMIT")
                return result

        try:
            return await asyncio.to_thread(call)
        except (sqlite3.Error, OSError):
            raise ServicesError("store_unavailable") from None

    async def issue(self, binding: ServiceBinding) -> None:
        check_binding(binding)

        def work(db: sqlite3.Connection) -> None:
            row = tuple(binding.__dict__.values())
            found = db.execute(
                f"SELECT {_COLUMNS} FROM bindings WHERE id = ?", (binding.id,)
            ).fetchone()
            if found is None:
                db.execute(
                    f"INSERT INTO bindings ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?)", row
                )
            elif tuple(found) != row:
                raise ServicesError("artifact_invalid", "conflicting revision")

        await self._run(work)

    async def activate(self, requirement: str, binding: str, by: str) -> None:
        def work(db: sqlite3.Connection) -> None:
            row = db.execute(
                "SELECT requirement_revision FROM bindings WHERE id = ?", (binding,)
            ).fetchone()
            if row is None or row[0] != requirement:
                raise ServicesError("binding_stale", binding)
            db.execute(
                "INSERT OR REPLACE INTO active (requirement, binding, by) VALUES (?,?,?)",
                (requirement, binding, by),
            )

        await self._run(work)

    async def retire(self, requirement: str, by: str) -> None:
        def work(db: sqlite3.Connection) -> None:
            db.execute("DELETE FROM active WHERE requirement = ?", (requirement,))

        await self._run(work)

    async def active(self, requirement: str) -> ServiceBinding | None:
        def work(db: sqlite3.Connection) -> ServiceBinding | None:
            row = db.execute(
                "SELECT b.id, b.binding_id, b.requirement_revision, b.export_revision,"
                " b.deployment_revision, b.resource_binding, b.evidence_artifact_id,"
                " b.evidence_sha256 FROM active a JOIN bindings b ON b.id = a.binding"
                " WHERE a.requirement = ?",
                (requirement,),
            ).fetchone()
            return ServiceBinding(*row) if row else None

        return await self._run(work)

    async def history(self, requirement: str) -> Sequence[ServiceBinding]:
        def work(db: sqlite3.Connection) -> list[ServiceBinding]:
            rows = db.execute(
                f"SELECT {_COLUMNS} FROM bindings WHERE requirement_revision = ? ORDER BY rowid",
                (requirement,),
            ).fetchall()
            return [ServiceBinding(*r) for r in rows]

        return await self._run(work)


__all__ = ["SqliteBindingStore"]
