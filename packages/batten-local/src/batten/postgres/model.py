"""What each model alias has spent, on PostgreSQL: one budget for every instance of a host,
kept across restarts.

A reservation adds up the window and inserts its estimate under one lock for the alias, in
database time, so two instances cannot both take the last of a budget. A row holds a scope, an
alias, a time and a number of tokens: never a person, a prompt or an answer. Rows older than the
alias's window go when the next call reserves."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, ClassVar, LiteralString

from batten.model import Budget
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    database_now,
)
from psycopg import AsyncCursor, sql

CREATE = (
    "CREATE TABLE {schema}.model_spend ("
    ' scope text COLLATE "C" NOT NULL, alias text COLLATE "C" NOT NULL,'
    " reservation uuid NOT NULL, at timestamptz NOT NULL,"
    " tokens bigint NOT NULL CHECK (tokens > 0),"
    " PRIMARY KEY (scope, alias, reservation))"
)
COMPONENT = Component(
    "model",
    (
        Migration(
            1,
            (CREATE,),
            (Grant("model_spend", ("SELECT", "INSERT", "UPDATE", "DELETE")),),
            additive=True,
        ),
    ),
)

LOCK: LiteralString = (
    "SELECT pg_advisory_xact_lock("
    "hashtextextended('batten.model_spend/' || %s || chr(31) || %s, 0))"
)
EXPIRE: LiteralString = (
    "DELETE FROM {}.model_spend WHERE scope = %s AND alias = %s AND at <= %s"
)
USED: LiteralString = (
    "SELECT coalesce(sum(tokens), 0)::bigint FROM {}.model_spend"
    " WHERE scope = %s AND alias = %s"
)
RESERVE: LiteralString = (
    "INSERT INTO {}.model_spend (scope, alias, reservation, at, tokens)"
    " VALUES (%s, %s, %s, %s, %s)"
)
SETTLE: LiteralString = (
    "UPDATE {}.model_spend SET tokens = %s"
    " WHERE scope = %s AND alias = %s AND reservation = %s"
)
RETURN: LiteralString = (
    "DELETE FROM {}.model_spend WHERE scope = %s AND alias = %s AND reservation = %s"
)

__all__ = ["COMPONENT", "PostgresSpend"]


class PostgresSpend:
    """`batten.model.SpendStore` over the family's connection source, for one scope. `clock`
    replaces the database's time in tests."""

    durable: ClassVar[bool] = True

    def __init__(
        self,
        source: ConnectionSource,
        scope: str,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._source, self._scope, self._clock = source, scope, clock

    def _q(self, text: LiteralString) -> sql.Composed:
        return sql.SQL(text).format(sql.Identifier(self._source.settings.schema))

    async def reserve(self, alias: str, tokens: int, budget: Budget) -> str | None:
        reservation, key = uuid.uuid4(), (self._scope, alias)

        async def work(cur: AsyncCursor[Any]) -> str | None:
            await cur.execute(LOCK, key)
            now = await database_now(cur, self._clock)
            expired = now - timedelta(seconds=budget.window_seconds)
            await cur.execute(self._q(EXPIRE), (*key, expired))
            await cur.execute(self._q(USED), key)
            row = await cur.fetchone()
            if row is None or row[0] + tokens > budget.tokens:
                return None
            await cur.execute(self._q(RESERVE), (*key, reservation, now, tokens))
            return reservation.hex

        return await self._source.run(work)

    async def settle(self, alias: str, reservation: str, tokens: int) -> None:
        key = (self._scope, alias, uuid.UUID(reservation))

        async def work(cur: AsyncCursor[Any]) -> None:
            if tokens > 0:
                await cur.execute(self._q(SETTLE), (tokens, *key))
            else:
                await cur.execute(self._q(RETURN), key)

        await self._source.run(work)
