"""The platform deployment ledger on PostgreSQL: request claims, append-only receipts and an
ownership lease, shared by the operator's CLI and the application.

`claim` reports who inserted the row, so two operators with one request ID cannot both run
effects; the lease serializes applies for one ownership scope in database time. Requests and
receipts are append-only (the runner installs the refuse-change triggers), so reconciliation
adds a receipt and never rewrites one. The application only reads; the deployer is the one
who writes, from a login of its own that holds the same runtime role."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, ClassVar, LiteralString, cast

from batten.platform import AssetError, Receipt
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
    database_now,
)
from psycopg import AsyncCursor, sql

CREATE_REQUESTS = (
    "CREATE TABLE {schema}.platform_requests ("
    ' scope text COLLATE "C" NOT NULL, request_id text COLLATE "C" NOT NULL,'
    " plan text NOT NULL, created_at timestamptz NOT NULL,"
    " PRIMARY KEY (scope, request_id))"
)
CREATE_RECEIPTS = (
    "CREATE TABLE {schema}.platform_receipts ("
    ' scope text COLLATE "C" NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,'
    ' receipt_id text COLLATE "C" NOT NULL, request_id text NOT NULL,'
    " manifest text NOT NULL, environment text NOT NULL, body text NOT NULL,"
    " created_at timestamptz NOT NULL, PRIMARY KEY (scope, seq),"
    " UNIQUE (scope, receipt_id))"
)
INDEX_RECEIPTS = (
    "CREATE INDEX platform_receipts_latest ON {schema}.platform_receipts"
    " (scope, manifest, environment, seq DESC)"
)
CREATE_LEASES = (
    "CREATE TABLE {schema}.platform_leases ("
    ' scope text COLLATE "C" NOT NULL, ownership text COLLATE "C" NOT NULL,'
    " holder text NOT NULL, expires_at timestamptz NOT NULL,"
    " PRIMARY KEY (scope, ownership))"
)

COMPONENT = Component(
    "platform",
    (
        Migration(
            1,
            (CREATE_REQUESTS, CREATE_RECEIPTS, INDEX_RECEIPTS, CREATE_LEASES),
            (Grant("platform_leases", ("SELECT", "INSERT", "UPDATE", "DELETE")),),
            additive=True,
            append_only=("platform_requests", "platform_receipts"),
        ),
    ),
)

__all__ = ["COMPONENT", "PostgresLedger"]


class PostgresLedger:
    """`platform.Ledger` over the family's connection source, for one application scope.
    A database failure is `capability_unavailable`; an ambiguous commit is the same, and a
    retried `claim` then reads as already claimed, so the apply is recovered, not repeated."""

    durable: ClassVar[bool] = True

    def __init__(
        self,
        source: ConnectionSource,
        scope: str,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._source, self._scope, self._clock = source, scope, clock
        self._schema = source.settings.schema

    def _t(self, template: str) -> sql.Composed:
        return sql.SQL(cast("LiteralString", template)).format(
            schema=sql.Identifier(self._schema)
        )

    async def _run(self, work: Any) -> Any:
        try:
            return await self._source.run(work)
        except StoreUnavailable:
            raise AssetError("capability_unavailable", "ledger") from None

    async def find(self, request_id: str) -> tuple[str, Receipt | None] | None:
        async def work(cur: AsyncCursor[Any]) -> tuple[str, Receipt | None] | None:
            await cur.execute(
                self._t(
                    "SELECT plan FROM {schema}.platform_requests"
                    " WHERE scope = %s AND request_id = %s"
                ),
                (self._scope, request_id),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            await cur.execute(
                self._t(
                    "SELECT body FROM {schema}.platform_receipts"
                    " WHERE scope = %s AND request_id = %s ORDER BY seq DESC LIMIT 1"
                ),
                (self._scope, request_id),
            )
            last = await cur.fetchone()
            return row[0], (Receipt(**json.loads(last[0])) if last else None)

        found: tuple[str, Receipt | None] | None = await self._run(work)
        return found

    async def claim(self, request_id: str, plan: str) -> bool:
        async def work(cur: AsyncCursor[Any]) -> bool:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._t(
                    "INSERT INTO {schema}.platform_requests"
                    " (scope, request_id, plan, created_at) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT DO NOTHING RETURNING request_id"
                ),
                (self._scope, request_id, plan, now),
            )
            return await cur.fetchone() is not None

        made: bool = await self._run(work)
        return made

    async def settle(self, receipt: Receipt) -> None:
        body = json.dumps({**receipt.__dict__, "mac": receipt.mac})

        async def work(cur: AsyncCursor[Any]) -> None:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._t(
                    "INSERT INTO {schema}.platform_receipts (scope, receipt_id,"
                    " request_id, manifest, environment, body, created_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
                ),
                (
                    self._scope,
                    receipt.receipt_id,
                    receipt.operation_id,
                    receipt.manifest,
                    receipt.environment,
                    body,
                    now,
                ),
            )

        await self._run(work)

    async def latest(self, manifest: str, environment: str) -> Receipt | None:
        async def work(cur: AsyncCursor[Any]) -> Receipt | None:
            await cur.execute(
                self._t(
                    "SELECT body FROM {schema}.platform_receipts WHERE scope = %s"
                    " AND manifest = %s AND environment = %s ORDER BY seq DESC LIMIT 1"
                ),
                (self._scope, manifest, environment),
            )
            row = await cur.fetchone()
            return Receipt(**json.loads(row[0])) if row else None

        found: Receipt | None = await self._run(work)
        return found

    async def lease(self, scope: str, holder: str, seconds: float) -> bool:
        async def work(cur: AsyncCursor[Any]) -> bool:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._t(
                    "INSERT INTO {schema}.platform_leases"
                    " (scope, ownership, holder, expires_at) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT (scope, ownership) DO UPDATE SET"
                    " holder = EXCLUDED.holder, expires_at = EXCLUDED.expires_at"
                    " WHERE platform_leases.holder = EXCLUDED.holder"
                    " OR platform_leases.expires_at <= %s RETURNING holder"
                ),
                (self._scope, scope, holder, now + timedelta(seconds=seconds), now),
            )
            return await cur.fetchone() is not None

        taken: bool = await self._run(work)
        return taken

    async def release(self, scope: str, holder: str) -> None:
        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(
                self._t(
                    "DELETE FROM {schema}.platform_leases"
                    " WHERE scope = %s AND ownership = %s AND holder = %s"
                ),
                (self._scope, scope, holder),
            )

        await self._run(work)
