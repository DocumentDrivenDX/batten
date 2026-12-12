"""A person's settings on PostgreSQL: one row per application, person and name.

Version 1 is additive, so a process that does not know this component keeps running.
The runtime role may read and replace a row. It is not granted DELETE. The row is not a grant.
"""

from __future__ import annotations

from typing import Any, ClassVar, LiteralString, cast

from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
)
from batten.settings import SettingsError, check_application, check_setting
from psycopg import AsyncCursor, sql

CREATE = (
    "CREATE TABLE {schema}.person_settings ("
    ' application text COLLATE "C" NOT NULL, person text COLLATE "C" NOT NULL,'
    ' name text COLLATE "C" NOT NULL, value text NOT NULL,'
    " PRIMARY KEY (application, person, name))"
)

COMPONENT = Component(
    "settings",
    (
        Migration(
            1,
            (CREATE,),
            (Grant("person_settings", ("SELECT", "INSERT", "UPDATE")),),
            additive=True,
        ),
    ),
)

__all__ = ["COMPONENT", "PostgresSettings"]


def _sql(template: str, schema: str) -> sql.Composed:
    return sql.SQL(cast("LiteralString", template)).format(
        schema=sql.Identifier(schema)
    )


class PostgresSettings:
    """`settings.Store` for one application (the family's scope). A database failure is
    `unavailable`, including an ambiguous commit: the next read shows what was kept."""

    durable: ClassVar[bool] = True

    def __init__(self, source: ConnectionSource, application: str) -> None:
        self._source = source
        self._schema = source.settings.schema
        self._application = check_application(application)

    async def _run(self, work: Any) -> Any:
        try:
            return await self._source.run(work)
        except StoreUnavailable:
            raise SettingsError("unavailable") from None

    def _t(self, template: str) -> sql.Composed:
        return _sql(template, self._schema)

    async def get(self, person: str, name: str) -> str | None:
        check_setting(person, name)

        async def work(cur: AsyncCursor[Any]) -> str | None:
            await cur.execute(
                self._t(
                    "SELECT value FROM {schema}.person_settings"
                    " WHERE application = %s AND person = %s AND name = %s"
                ),
                (self._application, person, name),
            )
            row = await cur.fetchone()
            return None if row is None else str(row[0])

        return await self._run(work)

    async def put(self, person: str, name: str, value: str) -> None:
        check_setting(person, name, value)

        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(
                self._t(
                    "INSERT INTO {schema}.person_settings"
                    " (application, person, name, value) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT (application, person, name)"
                    " DO UPDATE SET value = EXCLUDED.value"
                ),
                (self._application, person, name, value),
            )

        await self._run(work)
