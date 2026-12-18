"""Which workspace user a login belongs to, on PostgreSQL: one row per application and subject.

A subject is made from a login, and a login can be given to somebody else. A person whom a group
admits is on no roster that would notice, so the host keeps a pin: the first visit writes the
user id, and another user id with that login is refused until an operator releases the pin.

Version 1 is additive, so a process that does not know this component keeps running. The runtime
role may not delete a pin; `release` runs as the schema's owner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString

import psycopg
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
    database_now,
)
from batten.umf_postgres.hosted import connection_failure
from psycopg import AsyncConnection, AsyncCursor, sql

CREATE = (
    "CREATE TABLE {schema}.identity_pins ("
    ' application text COLLATE "C" NOT NULL, subject text COLLATE "C" NOT NULL,'
    ' user_id text COLLATE "C" NOT NULL,'
    " first_admitted timestamptz, last_admitted timestamptz,"
    " PRIMARY KEY (application, subject))"
)
COMPONENT = Component(
    "identity",
    (
        Migration(
            1,
            (CREATE,),
            (Grant("identity_pins", ("SELECT", "INSERT", "UPDATE")),),
            additive=True,
        ),
    ),
)
# One statement, so two instances that meet a new login at once agree on whose it is: the row
# the second one finds has either its own user id, or another and then no row comes back.
ADMIT: LiteralString = (
    "INSERT INTO {} AS pin (application, subject, user_id, first_admitted, last_admitted)"
    " VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (application, subject) DO UPDATE SET"
    " first_admitted = COALESCE(pin.first_admitted, EXCLUDED.first_admitted),"
    " last_admitted = EXCLUDED.last_admitted"
    " WHERE pin.user_id = EXCLUDED.user_id RETURNING user_id"
)
# The operator approved the roster, so it replaces what an admission pinned.
ROSTER: LiteralString = (
    "INSERT INTO {} AS pin (application, subject, user_id) VALUES (%s, %s, %s)"
    " ON CONFLICT (application, subject) DO UPDATE SET user_id = EXCLUDED.user_id,"
    " first_admitted = NULL, last_admitted = NULL WHERE pin.user_id <> EXCLUDED.user_id"
)
READ: LiteralString = (
    "SELECT user_id, first_admitted, last_admitted FROM {}"
    " WHERE application = %s AND subject = %s"
)
DELETE: LiteralString = (
    "DELETE FROM {} WHERE application = %s AND subject = %s AND user_id = %s"
)

__all__ = ["COMPONENT", "Pin", "PostgresPins", "pinned", "release"]


@dataclass(frozen=True)
class Pin:
    """Whose a login is. The times are of admissions by a group; a roster entry has none."""

    user_id: str
    first_admitted: datetime | None
    last_admitted: datetime | None


def _table(schema: str) -> sql.Identifier:
    return sql.Identifier(schema, "identity_pins")


class PostgresPins:
    """The pins of one application. A database failure raises `StoreUnavailable`. `clock`
    replaces the database's time in tests."""

    def __init__(
        self,
        source: ConnectionSource,
        application: str,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._source, self._application, self._clock = source, application, clock
        self._table = _table(source.settings.schema)

    async def admit(self, subject: str, user_id: str) -> bool:
        """Pin a new login, or note another admission of the same person. False when the login
        is pinned to somebody else."""

        async def work(cur: AsyncCursor[Any]) -> bool:
            now = await database_now(cur, self._clock)
            await cur.execute(
                sql.SQL(ADMIT).format(self._table),
                (self._application, subject, user_id, now, now),
            )
            return await cur.fetchone() is not None

        return await self._source.run(work)

    async def pin_roster(self, people: Mapping[str, str]) -> None:
        """Pin each subject of an approved roster to its user id."""
        rows = [(self._application, *item) for item in sorted(people.items())]

        async def work(cur: AsyncCursor[Any]) -> None:
            for row in rows:
                await cur.execute(sql.SQL(ROSTER).format(self._table), row)

        await self._source.run(work)


async def _as_owner(
    conninfo: str,
    schema: str,
    password: Callable[[], Awaitable[str]] | None,
    statement: LiteralString,
    values: tuple[str, ...],
) -> tuple[list[tuple[Any, ...]], int]:
    """Run one statement as the owner of the stores schema, for an operator."""
    extra: dict[str, Any] = {} if password is None else {"password": await password()}
    try:
        opened = await AsyncConnection.connect(conninfo, **extra)
    except psycopg.OperationalError as error:
        raise StoreUnavailable(code=connection_failure(error)) from None
    try:
        async with opened as conn:
            await conn.execute(
                sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(f"{schema}_owner"))
            )
            done = await conn.execute(sql.SQL(statement).format(_table(schema)), values)
            rows = await done.fetchall() if done.description else []
            return rows, done.rowcount
    except psycopg.Error as error:
        raise ValueError(
            f"pins not reached (SQLSTATE {error.sqlstate or 'none'})"
        ) from None


async def pinned(
    conninfo: str,
    schema: str,
    application: str,
    subject: str,
    *,
    password: Callable[[], Awaitable[str]] | None = None,
) -> Pin | None:
    """The pin of one login, read by an operator."""
    rows, _ = await _as_owner(conninfo, schema, password, READ, (application, subject))
    return Pin(*rows[0]) if rows else None


async def release(
    conninfo: str,
    schema: str,
    application: str,
    subject: str,
    user_id: str,
    *,
    password: Callable[[], Awaitable[str]] | None = None,
) -> bool:
    """Delete one pin, if it is still `user_id`'s. An operator does this after the old person's
    access is gone."""
    _, count = await _as_owner(
        conninfo, schema, password, DELETE, (application, subject, user_id)
    )
    return count == 1
