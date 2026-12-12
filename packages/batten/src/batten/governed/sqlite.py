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
    Operation,
    Result,
    Select,
    render,
)

__all__ = ["SqliteCatalog"]


def _quote(name: str) -> str:
    return '"' + name + '"'


def _local(table: str) -> str:
    return _quote(table.replace(".", "__"))


class SqliteCatalog:
    """`grants` maps a credential to `{ "catalog.schema.table": "read" | "write" }`."""

    def __init__(self, path: Path, grants: Mapping[str, Mapping[str, str]]) -> None:
        self._path, self._grants = path, {k: dict(v) for k, v in grants.items()}

    def _allowed(self, credential: str, operation: Operation) -> bool:
        level = self._grants.get(credential, {}).get(operation.table)
        if isinstance(operation, Select):
            return level in ("read", "write")
        return level == "write"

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

    async def execute(
        self, credential: str, operation: Operation, *, person: str | None = None
    ) -> Result:
        del person
        if not self._allowed(credential, operation):
            raise GovernedError("permission_denied", "grant")
        return await asyncio.to_thread(self._run, operation)

    def create_table(self, table: str, ddl_columns: str) -> None:
        """Operator setup: create `catalog.schema.table` with `ddl_columns` if missing."""
        with closing(sqlite3.connect(self._path)) as db:
            db.execute(f"CREATE TABLE IF NOT EXISTS {_local(table)} ({ddl_columns})")
            db.commit()
