"""Plumbing and housekeeping shared by the messaging store: the connection source, the scope,
error mapping, and the sweep and purge that make old work terminal and delete it."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any, LiteralString, TypeVar

from batten.messaging import Limits, MessagingError
from batten.postgres import ConnectionSource, StoreUnavailable, database_now
from psycopg import AsyncCursor, sql

from ._schema import OPEN, MaintenanceReport

T = TypeVar("T")
Clock = Callable[[], datetime]
SWEEP_EVERY_S = 5.0


class StoreBase:
    def __init__(
        self,
        source: ConnectionSource,
        scope: str,
        clock: Clock | None,
        poll_interval_ms: int,
    ) -> None:
        self._source, self._scope, self._clock = source, scope, clock
        self._poll = poll_interval_ms / 1000
        self._swept: dict[str, float] = {}

    async def maintain(
        self, limits: Limits, *, max_rows: int = 500
    ) -> MaintenanceReport:
        """Make expired and exhausted deliveries terminal, then delete messages whose
        retention and terminal retention have both passed and that have no open delivery.
        Run it from a schedule the host owns."""
        expired = exhausted = purged = 0
        for resource in await self._resources():
            while True:
                a, b = await self.sweep(resource, limits, max_rows=max_rows)
                expired, exhausted = expired + a, exhausted + b
                if a + b < max_rows:
                    break
        while True:
            count = await self._purge(limits, max_rows)
            purged += count
            if count < max_rows:
                return MaintenanceReport(expired, exhausted, purged)

    async def _resources(self) -> list[str]:
        async def work(cur: AsyncCursor[Any]) -> list[str]:
            await cur.execute(
                self._q(
                    "SELECT resource FROM {s}.messaging_resources WHERE scope = %s"
                ),
                (self._scope,),
            )
            return [row[0] for row in await cur.fetchall()]

        return await self._call(work)

    async def sweep(
        self, resource: str, limits: Limits, *, max_rows: int = 500
    ) -> tuple[int, int]:
        """One bounded round; rows another transaction holds are left for the next one.
        Returns the deliveries made expired and exhausted."""

        async def work(cur: AsyncCursor[Any]) -> tuple[int, int]:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._q(
                    "SELECT delivery_id, expires_at <= %s FROM"
                    " {s}.messaging_deliveries WHERE scope = %s AND resource = %s AND "
                    + OPEN
                    + " AND NOT (state = 'leased' AND visible_at > %s) AND"
                    " (expires_at <= %s OR (attempt >= %s AND visible_at <= %s))"
                    " ORDER BY visible_at LIMIT %s FOR UPDATE SKIP LOCKED"
                ),
                (
                    now,
                    self._scope,
                    resource,
                    now,
                    now,
                    limits.max_attempts,
                    now,
                    max_rows,
                ),
            )
            rows = await cur.fetchall()
            for flag, state in ((True, "expired"), (False, "exhausted")):
                ids = [r[0] for r in rows if r[1] is flag]
                if ids:
                    await cur.execute(
                        self._q(
                            "UPDATE {s}.messaging_deliveries SET state = %s,"
                            " visible_at = NULL, settled_at = %s"
                            " WHERE delivery_id = ANY(%s::text[])"
                        ),
                        (state, now, ids),
                    )
            return (
                sum(1 for r in rows if r[1] is True),
                sum(1 for r in rows if r[1] is False),
            )

        return await self._call(work)

    async def _sweep_due(self, resource: str, limits: Limits) -> None:
        last = self._swept.get(resource)
        if last is not None and time.monotonic() - last < SWEEP_EVERY_S:
            return
        self._swept[resource] = time.monotonic()
        await self.sweep(resource, limits, max_rows=100)

    async def _purge(self, limits: Limits, max_rows: int) -> int:
        async def work(cur: AsyncCursor[Any]) -> int:
            now = await database_now(cur, self._clock)
            cutoff = now - timedelta(milliseconds=limits.terminal_retention_ms)
            # No row lock: deleting needs only DELETE, and a concurrent purge that loses
            # a row simply deletes fewer.
            await cur.execute(
                self._q(
                    "DELETE FROM {s}.messaging_messages WHERE (scope, resource, message_id)"
                    " IN (SELECT m.scope, m.resource, m.message_id"
                    " FROM {s}.messaging_messages m"
                    " WHERE m.scope = %s AND m.expires_at <= %s AND NOT EXISTS ("
                    " SELECT 1 FROM {s}.messaging_deliveries d WHERE d.scope = m.scope"
                    " AND d.resource = m.resource AND d.message_id = m.message_id"
                    " AND d." + OPEN + ")"
                    " ORDER BY m.expires_at LIMIT %s)"
                ),
                (self._scope, cutoff, max_rows),
            )
            return cur.rowcount

        return await self._call(work)

    async def _call(self, work: Callable[[AsyncCursor[Any]], Awaitable[T]]) -> T:
        try:
            return await self._source.run(work)
        except StoreUnavailable as error:
            raise MessagingError(
                "unavailable", "unknown" if error.ambiguous else "none"
            ) from None

    def _q(self, text: LiteralString) -> Any:
        return sql.SQL(text).format(s=sql.Identifier(self._source.settings.schema))


async def one(cur: AsyncCursor[Any]) -> Any:
    row = await cur.fetchone()
    if row is None:
        raise StoreUnavailable
    return row
