"""Pending transfer tokens on PostgreSQL: one that any instance of a host issued is honoured
once, by whichever instance is asked first (CONTRACT-012).

Spending a token deletes its row, in one statement and in database time, so two instances
cannot both have it. The table holds a token's SHA-256, never the token. Rows that expired go
when the next token is issued."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any, ClassVar, LiteralString, TypeVar

from batten.asgi import TransferLimits, TransferTicket
from batten.contracts import Actor, ArtifactRef
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
    database_now,
)
from batten.storage import StorageError
from psycopg import AsyncCursor, sql

T = TypeVar("T")
CREATE = (
    "CREATE TABLE {schema}.transfer_tokens ("
    ' application text COLLATE "C" NOT NULL, token_sha256 bytea NOT NULL,'
    ' person text COLLATE "C" NOT NULL, session text NOT NULL,'
    " release text NOT NULL, operation text NOT NULL, request_id text NOT NULL,"
    " resource text NOT NULL, object_key text NOT NULL, media_type text NOT NULL,"
    " size_bytes bigint CHECK (size_bytes >= 0), disposition text NOT NULL,"
    " assigned_key boolean NOT NULL,"
    " expires_at timestamptz NOT NULL,"
    " PRIMARY KEY (application, token_sha256))"
)
COMPONENT = Component(
    "transfers",
    (
        Migration(
            1,
            (CREATE,),
            (Grant("transfer_tokens", ("SELECT", "INSERT", "DELETE")),),
            additive=True,
        ),
    ),
)

LOCK: LiteralString = (
    "SELECT pg_advisory_xact_lock(hashtextextended('batten.transfer_tokens/' || %s, 0))"
)
EXPIRE: LiteralString = (
    "DELETE FROM {}.transfer_tokens WHERE application = %s AND expires_at <= %s"
)
PENDING: LiteralString = (
    "SELECT count(*), count(*) FILTER (WHERE person = %s)"
    " FROM {}.transfer_tokens WHERE application = %s"
)
COLUMNS: LiteralString = (
    "person, session, release, operation, request_id,"
    " resource, object_key, media_type, size_bytes, disposition, assigned_key"
)
ADD: LiteralString = (
    "INSERT INTO {}.transfer_tokens (application, token_sha256, expires_at, "
    + COLUMNS
    + ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
TAKE: LiteralString = (
    "DELETE FROM {}.transfer_tokens WHERE application = %s AND token_sha256 = %s"
    " RETURNING expires_at > %s, " + COLUMNS
)

__all__ = ["COMPONENT", "PostgresTransferTokens"]


class PostgresTransferTokens:
    """`batten.asgi.TransferTokens` over the family's connection source, for one application.
    A database failure is `StorageError("unavailable")`, including a commit whose result is
    unknown: the token is then not honoured. `clock` replaces the database's time in tests."""

    durable: ClassVar[bool] = True

    def __init__(
        self,
        source: ConnectionSource,
        application: str,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._source, self._application, self._clock = source, application, clock

    def _q(self, text: LiteralString) -> sql.Composed:
        return sql.SQL(text).format(sql.Identifier(self._source.settings.schema))

    async def _run(self, work: Callable[[AsyncCursor[Any]], Awaitable[T]]) -> T:
        try:
            return await self._source.run(work)
        except StoreUnavailable:
            raise StorageError("unavailable") from None

    async def add(
        self, token: str, ticket: TransferTicket, limits: TransferLimits
    ) -> bool:
        actor, application = ticket.actor, self._application

        async def work(cur: AsyncCursor[Any]) -> bool:
            await cur.execute(LOCK, (application,))
            now = await database_now(cur, self._clock)
            await cur.execute(self._q(EXPIRE), (application, now))
            await cur.execute(self._q(PENDING), (actor.subject, application))
            row = await cur.fetchone()
            if (
                row is None
                or row[0] >= limits.max_pending
                or row[1] >= limits.max_pending_per_person
            ):
                return False
            await cur.execute(
                self._q(ADD),
                (
                    application,
                    _digest(token),
                    now + timedelta(seconds=limits.ttl_seconds),
                    actor.subject,
                    actor.session,
                    ticket.application.digest,
                    ticket.operation,
                    ticket.request_id,
                    ticket.resource,
                    ticket.key,
                    ticket.media_type,
                    ticket.size_bytes,
                    ticket.disposition,
                    ticket.assigned_key,
                ),
            )
            return True

        return await self._run(work)

    async def take(self, token: str) -> TransferTicket | None:
        async def work(cur: AsyncCursor[Any]) -> tuple[Any, ...] | None:
            now = await database_now(cur, self._clock)
            await cur.execute(self._q(TAKE), (self._application, _digest(token), now))
            return await cur.fetchone()

        row = await self._run(work)
        if row is None or not row[0]:
            return None
        person, session, release, *rest = row[1:]
        return TransferTicket(
            Actor(person, session), ArtifactRef(self._application, release), *rest
        )


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
