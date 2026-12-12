"""The local twin of `person_settings`: one SQLite file, the same key as PostgreSQL.

A Databricks App's disk is lost at a restart, so the deployed host uses
`batten.postgres.settings` instead. This file is for a local process and for tests.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import TypeVar

from batten.settings import SettingsError, check_application, check_setting

__all__ = ["SqliteSettings"]
T = TypeVar("T")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS person_settings (
  application TEXT NOT NULL, person TEXT NOT NULL, name TEXT NOT NULL,
  value TEXT NOT NULL, PRIMARY KEY (application, person, name));
"""


class SqliteSettings:
    """Rows survive a new instance on the same file. Another application does not see them."""

    def __init__(self, path: Path, application: str) -> None:
        self._path = path
        self._application = check_application(application)
        self._ready = False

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

    async def get(self, person: str, name: str) -> str | None:
        check_setting(person, name)

        def work(db: sqlite3.Connection) -> str | None:
            row = db.execute(
                "SELECT value FROM person_settings WHERE application = ?"
                " AND person = ? AND name = ?",
                (self._application, person, name),
            ).fetchone()
            return None if row is None else str(row[0])

        return await self._run(self._read, work)

    async def put(self, person: str, name: str, value: str) -> None:
        check_setting(person, name, value)

        def work(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT INTO person_settings (application, person, name, value)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (application, person, name)"
                " DO UPDATE SET value = excluded.value",
                (self._application, person, name, value),
            )

        await self._run(self._write, work)

    async def _run(
        self,
        call: Callable[[Callable[[sqlite3.Connection], T]], T],
        work: Callable[[sqlite3.Connection], T],
    ) -> T:
        try:
            return await asyncio.to_thread(call, work)
        except SettingsError:
            raise
        except (sqlite3.Error, OSError):
            raise SettingsError("unavailable") from None
