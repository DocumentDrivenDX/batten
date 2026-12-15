"""A local catalog in one SQLite file whose grants stand in for the platform's.

A person's credential is the key into `grants`, which an operator fills in the way a
platform administrator grants access. It exists so an application can be built and tested
without a workspace; it is not Unity Catalog.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from batten.governed import (
    GovernedError,
    NamedRead,
    Operation,
    Result,
    Select,
    TableGrants,
    render,
)

__all__ = ["SqliteCatalog"]


def _quote(name: str) -> str:
    return '"' + name + '"'


def _local(table: str) -> str:
    return _quote(table.replace(".", "__"))


class _Reads:
    """Lets a statement read its own sources and nothing else, as SQLite resolves names."""

    def __init__(self, operation: NamedRead) -> None:
        self._tables = {s.table.replace(".", "__").lower() for s in operation.sources}
        self.refused = False

    def __call__(self, action: int, first: str | None, *_: str | None) -> int:
        if action in (
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_FUNCTION,
            sqlite3.SQLITE_RECURSIVE,
        ) or (
            action == sqlite3.SQLITE_READ
            and first is not None
            and first.lower() in self._tables
        ):
            return sqlite3.SQLITE_OK
        self.refused = True
        return sqlite3.SQLITE_DENY


class SqliteCatalog:
    """`grants` maps a credential to `{ "catalog.schema.table": "read" | "write" }`."""

    def __init__(self, path: Path, grants: Mapping[str, Mapping[str, str]]) -> None:
        self._path, self._grants = path, {k: dict(v) for k, v in grants.items()}

    def _allowed(self, credential: str, operation: Operation) -> bool:
        granted = self._grants.get(credential, {})
        if isinstance(operation, NamedRead):
            return all(
                granted.get(s.table) in ("read", "write") for s in operation.sources
            )
        level = granted.get(operation.table)
        if isinstance(operation, Select):
            return level in ("read", "write")
        return level == "write"

    def _read(self, operation: NamedRead) -> Result:
        sql, params = render(operation, _quote, _local)
        guard = _Reads(operation)
        with closing(sqlite3.connect(self._path)) as db:
            db.set_authorizer(guard)
            try:
                cursor = db.execute(sql, params)
                rows = cursor.fetchmany(operation.limit + 1)
            except sqlite3.DatabaseError as error:
                if guard.refused or "no such" in str(error):
                    raise GovernedError("source_refused", "statement") from None
                raise GovernedError("unavailable") from None
            names = tuple(d[0] for d in cursor.description or ())
        return Result(
            "sqlite",
            datetime.now(UTC),
            names,
            tuple(rows[: operation.limit]),
            truncated=len(rows) > operation.limit,
        )

    def _run(self, operation: Operation) -> Result:
        sql, params = render(operation, _quote, _local)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path)) as db:
            try:
                cursor = db.execute(sql, params)
                rows = cursor.fetchall() if isinstance(operation, Select) else []
                db.commit()
            except sqlite3.OperationalError as error:
                db.rollback()
                if "no such" in str(error):
                    raise GovernedError("source_refused", "missing") from None
                raise GovernedError("unavailable") from None
            except sqlite3.IntegrityError:
                db.rollback()
                raise GovernedError("source_refused", "constraint") from None
            names = tuple(d[0] for d in cursor.description or ())
            affected = 0 if isinstance(operation, Select) else max(cursor.rowcount, 0)
            return Result("sqlite", datetime.now(UTC), names, tuple(rows), affected)

    async def execute(self, credential: str, operation: Operation) -> Result:
        if not self._allowed(credential, operation):
            raise GovernedError("permission_denied", "grant")
        if isinstance(operation, NamedRead):
            return await asyncio.to_thread(self._read, operation)
        return await asyncio.to_thread(self._run, operation)

    async def grants(self, credential: str, tables: tuple[str, ...]) -> TableGrants:
        """Every table's level; this catalog's own grants are the whole answer."""
        held = self._grants.get(credential, {})
        return TableGrants(
            "sqlite", datetime.now(UTC), {t: held.get(t, "none") for t in tables}
        )

    def create_table(self, table: str, ddl_columns: str) -> None:
        """Operator setup: create `catalog.schema.table` with `ddl_columns` if missing."""
        with closing(sqlite3.connect(self._path)) as db:
            db.execute(f"CREATE TABLE IF NOT EXISTS {_local(table)} ({ddl_columns})")
            db.commit()
