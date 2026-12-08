"""The realtime relay on PostgreSQL: a table the instances of one application poll.

A message is held in the store schema for at most `retention_s` (30 s by default) so another
instance can deliver it; nothing is kept as history and a viewer that connects later never
receives it. Delivery stays at most once: each instance reads with an increasing cursor and
skips its own messages, which it already delivered locally. Order within a channel follows a
head row that is locked until commit, so a reader never skips a sequence number. The shared
publish ceiling is a fixed bucket counter, so it may admit up to twice its count across a
bucket boundary; the broker's own sliding window is the exact first filter. `LISTEN/NOTIFY`
is not used: polling works through a database that scales to zero."""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, LiteralString

from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
    database_now,
)
from batten.realtime import ChannelSpec, Limits, Message, RealtimeError, RelayLost
from psycopg import AsyncCursor, sql

MAX_BODY = 65_536
BATCH = 200
PURGE_LIMIT = 20
BACKOFF = (0.25, 5.0)

CREATE_HEADS = (
    "CREATE TABLE {schema}.realtime_heads ("
    ' scope text COLLATE "C" PRIMARY KEY, seq bigint NOT NULL CHECK (seq >= 0))'
)
CREATE_EVENTS = (
    "CREATE TABLE {schema}.realtime_events ("
    ' scope text COLLATE "C" NOT NULL, seq bigint NOT NULL CHECK (seq >= 1),'
    ' channel text COLLATE "C" NOT NULL, to_subject text, origin text NOT NULL,'
    " body text NOT NULL, at timestamptz NOT NULL, PRIMARY KEY (scope, seq))"
)
INDEX_EVENTS = "CREATE INDEX realtime_events_at ON {schema}.realtime_events (at)"
CREATE_WINDOWS = (
    "CREATE TABLE {schema}.realtime_windows ("
    ' scope text COLLATE "C" NOT NULL, channel text COLLATE "C" NOT NULL,'
    " window_seconds double precision NOT NULL, bucket timestamptz NOT NULL,"
    " sends integer NOT NULL,"
    " PRIMARY KEY (scope, channel, window_seconds, bucket))"
)

COMPONENT = Component(
    "realtime",
    (
        Migration(
            1,
            (CREATE_HEADS, CREATE_EVENTS, INDEX_EVENTS, CREATE_WINDOWS),
            (
                Grant("realtime_heads", ("SELECT", "INSERT", "UPDATE")),
                Grant("realtime_events", ("SELECT", "INSERT", "DELETE")),
                Grant("realtime_windows", ("SELECT", "INSERT", "UPDATE", "DELETE")),
            ),
            additive=True,
        ),
    ),
)


class PostgresRealtimeRelay:
    """`realtime.Relay` over the family's connection source, for one scope.

    The constructor does no I/O. Polling runs only while the broker says this instance has a
    viewer, so an idle app issues no queries. `clock` replaces the database's `now()`."""

    def __init__(
        self,
        source: ConnectionSource,
        scope: str,
        *,
        poll_interval_s: float = 0.5,
        retention_s: float = 30.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not (poll_interval_s > 0 and retention_s > 0):
            raise ValueError("relay poll interval and retention must be positive")
        self._source, self._scope, self._clock = source, scope, clock
        self._interval, self._retention = poll_interval_s, retention_s
        self._origin = secrets.token_hex(8)
        self._deliver: Callable[[Message, str | None], None] | None = None
        self._task: asyncio.Task[None] | None = None
        self._cursor: int | None = None

    @property
    def cursor(self) -> int | None:
        """The last sequence number this instance has read, or None while not watching."""
        return self._cursor

    def attach(self, deliver: Callable[[Message, str | None], None]) -> None:
        self._deliver = deliver

    async def watch(self, active: bool) -> None:
        if active and self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._poll())
        elif not active:
            await self._stop()

    async def aclose(self) -> None:
        await self._stop()

    async def _stop(self) -> None:
        task, self._task, self._cursor = self._task, None, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # -- send ---------------------------------------------------------------------

    async def send(
        self, spec: ChannelSpec, value: object, to: str | None, *, limit: Limits
    ) -> None:
        """Take a token from the shared window and append the message, in one transaction.
        A full window is `backpressure` and writes nothing; any other failure is
        `RelayLost`, and an ambiguous commit is never retried."""
        body = json.dumps(value, allow_nan=False)
        if len(body.encode()) > MAX_BODY:
            raise RelayLost("message too large")
        seconds = limit.window_seconds

        async def work(cur: AsyncCursor[Any]) -> bool:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._q(
                    "INSERT INTO {}.realtime_windows (scope, channel, window_seconds,"
                    " bucket, sends) VALUES (%s, %s, %s::double precision,"
                    " date_bin(make_interval(secs => %s::double precision),"
                    " %s::timestamptz, '2000-01-01 00:00:00+00'::timestamptz), 1)"
                    " ON CONFLICT (scope, channel, window_seconds, bucket)"
                    " DO UPDATE SET sends = realtime_windows.sends + 1"
                    " WHERE realtime_windows.sends < %s RETURNING sends"
                ),
                (self._scope, spec.id, seconds, seconds, now, limit.publishes),
            )
            if await cur.fetchone() is None:
                raise RealtimeError("backpressure", spec.id)
            await cur.execute(
                self._q(
                    "INSERT INTO {}.realtime_heads (scope, seq) VALUES (%s, 1)"
                    " ON CONFLICT (scope) DO UPDATE SET seq = realtime_heads.seq + 1"
                    " RETURNING seq"
                ),
                (self._scope,),
            )
            head = await cur.fetchone()
            if head is None:
                raise StoreUnavailable
            await cur.execute(
                self._q(
                    "INSERT INTO {}.realtime_events (scope, seq, channel, to_subject,"
                    " origin, body, at) VALUES (%s, %s, %s, %s, %s, %s, %s)"
                ),
                (self._scope, head[0], spec.id, to, self._origin, body, now),
            )
            await self._purge(cur, now)
            return True

        try:
            await self._source.run(work)
        except StoreUnavailable:
            raise RelayLost("store unavailable") from None

    async def _purge(self, cur: AsyncCursor[Any], now: datetime) -> None:
        """Bounded: messages past retention and counter rows no window can read again."""
        await cur.execute(
            self._q(
                "DELETE FROM {0}.realtime_events WHERE scope = %s AND seq IN"
                " (SELECT seq FROM {0}.realtime_events WHERE scope = %s AND at < %s"
                " ORDER BY seq LIMIT %s)"
            ),
            (
                self._scope,
                self._scope,
                now - timedelta(seconds=self._retention),
                PURGE_LIMIT,
            ),
        )
        await cur.execute(
            self._q(
                "DELETE FROM {0}.realtime_windows WHERE ctid IN (SELECT ctid FROM"
                " {0}.realtime_windows WHERE scope = %s AND bucket < %s::timestamptz -"
                " make_interval(secs => window_seconds * 2) LIMIT %s)"
            ),
            (self._scope, now, PURGE_LIMIT),
        )

    # -- poll ---------------------------------------------------------------------

    async def poll_once(self) -> int:
        """Read forward from the cursor once and hand each message from another instance to
        the broker. The first call starts at the current head (no replay). Returns the number
        of rows read; raises `StoreUnavailable` when the store fails."""
        if self._cursor is None:
            self._cursor = await self._run(self._head)
        rows = await self._run(self._read)
        if rows:
            self._cursor = rows[-1][0]
        deliver = self._deliver
        for _, channel, to, origin, body, at in rows:
            if origin != self._origin and deliver is not None:
                deliver(Message(channel, json.loads(body), at), to)
        return len(rows)

    async def _poll(self) -> None:
        """Poll while watched. A store failure backs off and resumes from the cursor;
        messages purged meanwhile are lost, which the contract allows."""
        delay = BACKOFF[0]
        while True:
            try:
                count = await self.poll_once()
            except StoreUnavailable:
                await asyncio.sleep(delay)
                delay = min(delay * 2, BACKOFF[1])
                continue
            delay = BACKOFF[0]
            if count < BATCH:
                await asyncio.sleep(self._interval)

    async def _run(self, work: Callable[[AsyncCursor[Any]], Any]) -> Any:
        return await self._source.run(work, retry=False)

    async def _head(self, cur: AsyncCursor[Any]) -> int:
        await cur.execute(
            self._q("SELECT seq FROM {}.realtime_heads WHERE scope = %s"),
            (self._scope,),
        )
        row = await cur.fetchone()
        return 0 if row is None else int(row[0])

    async def _read(self, cur: AsyncCursor[Any]) -> list[Any]:
        await cur.execute(
            self._q(
                "SELECT seq, channel, to_subject, origin, body, at FROM"
                " {}.realtime_events WHERE scope = %s AND seq > %s ORDER BY seq LIMIT %s"
            ),
            (self._scope, self._cursor, BATCH),
        )
        return list(await cur.fetchall())

    def _q(self, text: LiteralString) -> Any:
        return sql.SQL(text).format(sql.Identifier(self._source.settings.schema))


__all__ = ["COMPONENT", "PostgresRealtimeRelay"]
