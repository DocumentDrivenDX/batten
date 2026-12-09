"""The notification send ledger on PostgreSQL: claim, commit and release in database time.

A claim reserves the key and takes a token from every applicable window in one transaction,
so two instances cannot both send one key and a refused claim spends nothing. Delivery is at
most one concurrent attempt per key and at-least-once overall (see `batten.notify.SendLedger`).
Windows are fixed buckets aligned to database time, so a ceiling may admit up to twice its
count across a bucket boundary; the in-memory ledger slides. No address, subject or body is
stored."""

from __future__ import annotations

import hashlib
import json
import random
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any, ClassVar, LiteralString, TypeVar

from batten.notify import Limits, NotifyError, Receipt, Reservation
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
    database_now,
)
from psycopg import AsyncCursor, sql

T = TypeVar("T")
DAY = 86_400.0
PRUNE_LIMIT = 500

CREATE_SENDS = (
    "CREATE TABLE {schema}.notify_sends ("
    ' scope text COLLATE "C" NOT NULL, channel text COLLATE "C" NOT NULL,'
    ' key text COLLATE "C" NOT NULL,'
    " state text NOT NULL CHECK (state IN ('sending', 'accepted')),"
    " fingerprint text NOT NULL, recipient text NOT NULL, token text NOT NULL,"
    " provider_id text, accepted_at timestamptz, claimed_until timestamptz,"
    " created_at timestamptz NOT NULL,"
    " PRIMARY KEY (scope, channel, key))"
)
INDEX_ACCEPTED = (
    "CREATE INDEX notify_sends_accepted ON {schema}.notify_sends (accepted_at)"
    " WHERE state = 'accepted'"
)
INDEX_SENDING = (
    "CREATE INDEX notify_sends_sending ON {schema}.notify_sends (created_at)"
    " WHERE state = 'sending'"
)
CREATE_WINDOWS = (
    "CREATE TABLE {schema}.notify_windows ("
    ' scope text COLLATE "C" NOT NULL, channel text COLLATE "C" NOT NULL,'
    ' subject text COLLATE "C" NOT NULL, window_seconds double precision NOT NULL,'
    " bucket timestamptz NOT NULL, sends integer NOT NULL,"
    " PRIMARY KEY (scope, channel, subject, window_seconds, bucket))"
)

COMPONENT = Component(
    "notify",
    (
        Migration(
            1,
            (CREATE_SENDS, INDEX_ACCEPTED, INDEX_SENDING, CREATE_WINDOWS),
            (
                Grant("notify_sends", ("SELECT", "INSERT", "UPDATE", "DELETE")),
                Grant("notify_windows", ("SELECT", "INSERT", "UPDATE", "DELETE")),
            ),
            additive=True,
        ),
    ),
)


def _fingerprint(recipient: str, template: str) -> str:
    return hashlib.sha256(f"{recipient}\0{template}".encode()).hexdigest()


def _text(value: str) -> str:
    """Stored form of a caller's string: JSON, so a NUL or a lone surrogate (which a
    PostgreSQL text column refuses) round-trips."""
    return json.dumps(value)


def _plain(stored: str) -> str:
    return str(json.loads(stored))


class PostgresSendLedger:
    """`notify.SendLedger` over the family's connection source, for one scope.

    `clock` replaces the database's `now()` for tests. `retention_days` is how long an
    accepted key keeps returning its first receipt (1 to 365)."""

    durable: ClassVar[bool] = True

    def __init__(
        self,
        source: ConnectionSource,
        scope: str,
        *,
        clock: Callable[[], datetime] | None = None,
        retention_days: int = 30,
        prune_every: int = 32,
    ) -> None:
        if not 1 <= retention_days <= 365 or prune_every < 1:
            raise ValueError("notify ledger retention or prune interval out of range")
        self._source, self._scope, self._clock = source, scope, clock
        self._retention = timedelta(days=retention_days)
        self._prune_every = prune_every

    # -- protocol -----------------------------------------------------------------

    async def claim(
        self,
        channel: str,
        key: str,
        recipient: str,
        template: str,
        limits: Limits,
        lease_seconds: float,
    ) -> Receipt | Reservation:
        token = secrets.token_hex(16)
        fingerprint = _fingerprint(recipient, template)
        stored_key, stored_recipient = _text(key), _text(recipient)
        windows = self._windows(recipient, limits)
        prune = random.randrange(self._prune_every) == 0

        async def work(cur: AsyncCursor[Any]) -> Receipt | Reservation:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._q(
                    "INSERT INTO {}.notify_sends (scope, channel, key, state,"
                    " fingerprint, recipient, token, claimed_until, created_at)"
                    " VALUES (%s, %s, %s, 'sending', %s, %s, %s, %s, %s)"
                    " ON CONFLICT (scope, channel, key) DO UPDATE SET token = %s,"
                    " claimed_until = %s, recipient = %s, created_at = %s"
                    " WHERE notify_sends.state = 'sending'"
                    " AND notify_sends.claimed_until < %s"
                    " AND notify_sends.fingerprint = %s RETURNING token"
                ),
                (
                    self._scope,
                    channel,
                    stored_key,
                    fingerprint,
                    stored_recipient,
                    token,
                    now + timedelta(seconds=lease_seconds),
                    now,
                    token,
                    now + timedelta(seconds=lease_seconds),
                    stored_recipient,
                    now,
                    now,
                    fingerprint,
                ),
            )
            if await cur.fetchone() is None:
                return await self._existing(cur, channel, key, stored_key, fingerprint)
            for subject, seconds, count in windows:
                await self._take(cur, channel, subject, seconds, count, now)
            if prune:
                await self._prune(cur, now)
            return Reservation(channel, key, recipient, token)

        return await self._run(channel, work)

    async def commit(self, reservation: Reservation, provider_id: str) -> Receipt:
        channel, stored_key = reservation.channel, _text(reservation.key)

        async def work(cur: AsyncCursor[Any]) -> Receipt | None:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._q(
                    "UPDATE {}.notify_sends SET state = 'accepted', provider_id = %s,"
                    " accepted_at = %s, claimed_until = NULL"
                    " WHERE scope = %s AND channel = %s AND key = %s AND token = %s"
                    " AND state = 'sending' RETURNING recipient, provider_id, accepted_at"
                ),
                (provider_id, now, self._scope, channel, stored_key, reservation.token),
            )
            row = await cur.fetchone()
            if row is None:
                # A second commit by the owner returns what the first stored.
                await cur.execute(
                    self._q(
                        "SELECT recipient, provider_id, accepted_at FROM"
                        " {}.notify_sends WHERE scope = %s AND channel = %s AND key = %s"
                        " AND token = %s AND state = 'accepted'"
                    ),
                    (self._scope, channel, stored_key, reservation.token),
                )
                row = await cur.fetchone()
            if row is None:
                return None
            return self._receipt(channel, reservation.key, row)

        receipt = await self._run(channel, work)
        if receipt is None:
            raise NotifyError("unavailable", channel)
        return receipt

    async def release(self, reservation: Reservation) -> None:
        stored_key = _text(reservation.key)

        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(
                self._q(
                    "DELETE FROM {}.notify_sends WHERE scope = %s AND channel = %s"
                    " AND key = %s AND token = %s AND state = 'sending'"
                ),
                (self._scope, reservation.channel, stored_key, reservation.token),
            )

        await self._run(reservation.channel, work)

    # -- statements ---------------------------------------------------------------

    @staticmethod
    def _windows(recipient: str, limits: Limits) -> list[tuple[str, float, int]]:
        """Each window once, strictest limit if two coincide, in a fixed order so two claims
        cannot deadlock on the counter rows."""
        found: dict[tuple[str, float], int] = {
            ("", limits.window_seconds): limits.sends
        }

        def add(subject: str, seconds: float, count: int | None) -> None:
            if count is not None:
                at = (subject, seconds)
                found[at] = min(count, found.get(at, count))

        add(f"r:{_text(recipient)}", limits.window_seconds, limits.per_recipient)
        add("", DAY, limits.daily)
        return [(s, w, c) for (s, w), c in sorted(found.items())]

    async def _take(
        self,
        cur: AsyncCursor[Any],
        channel: str,
        subject: str,
        seconds: float,
        count: int,
        now: datetime,
    ) -> None:
        """One token from one window; a full window rolls the whole claim back."""
        await cur.execute(
            self._q(
                "INSERT INTO {}.notify_windows (scope, channel, subject, window_seconds,"
                " bucket, sends) VALUES (%s, %s, %s, %s::double precision,"
                " date_bin(make_interval(secs => %s::double precision), %s::timestamptz,"
                " '2000-01-01 00:00:00+00'::timestamptz), 1)"
                " ON CONFLICT (scope, channel, subject, window_seconds, bucket)"
                " DO UPDATE SET sends = notify_windows.sends + 1"
                " WHERE notify_windows.sends < %s RETURNING sends"
            ),
            (self._scope, channel, subject, seconds, seconds, now, count),
        )
        if await cur.fetchone() is None:
            raise NotifyError("backpressure", channel)

    async def _existing(
        self,
        cur: AsyncCursor[Any],
        channel: str,
        key: str,
        stored_key: str,
        fingerprint: str,
    ) -> Receipt:
        """The key is held: the first receipt, a conflict, or a live claim (all raised or
        returned; nothing here changes the row)."""
        await cur.execute(
            self._q(
                "SELECT state, fingerprint, recipient, provider_id, accepted_at"
                " FROM {}.notify_sends WHERE scope = %s AND channel = %s AND key = %s"
            ),
            (self._scope, channel, stored_key),
        )
        row = await cur.fetchone()
        if row is None:
            raise StoreUnavailable  # released between the two statements
        if row[1] != fingerprint:
            raise NotifyError("invalid_request", "key")
        if row[0] == "accepted":
            return self._receipt(channel, key, row[2:])
        raise NotifyError("backpressure", "in_flight")

    @staticmethod
    def _receipt(channel: str, key: str, row: Any) -> Receipt:
        return Receipt(channel, _plain(row[0]), key, "accepted", row[1], row[2])

    async def _prune(self, cur: AsyncCursor[Any], now: datetime) -> None:
        """Bounded housekeeping on the claim path: accepted keys past retention, abandoned
        claims, and counter rows no window can read again."""
        cutoff = now - self._retention
        for statement, args in (
            (
                "DELETE FROM {0}.notify_sends WHERE ctid IN (SELECT ctid FROM"
                " {0}.notify_sends WHERE state = 'accepted' AND accepted_at < %s"
                " LIMIT %s)",
                (cutoff, PRUNE_LIMIT),
            ),
            (
                "DELETE FROM {0}.notify_sends WHERE ctid IN (SELECT ctid FROM"
                " {0}.notify_sends WHERE state = 'sending' AND created_at < %s"
                " LIMIT %s)",
                (cutoff, PRUNE_LIMIT),
            ),
            (
                "DELETE FROM {0}.notify_windows WHERE ctid IN (SELECT ctid FROM"
                " {0}.notify_windows WHERE bucket < %s::timestamptz -"
                " make_interval(secs => window_seconds * 2) LIMIT %s)",
                (now, PRUNE_LIMIT),
            ),
        ):
            await cur.execute(self._q(statement), args)

    async def _run(
        self, channel: str, work: Callable[[AsyncCursor[Any]], Awaitable[T]]
    ) -> T:
        try:
            return await self._source.run(work)
        except StoreUnavailable:
            raise NotifyError("unavailable", channel) from None

    def _q(self, text: LiteralString) -> Any:
        return sql.SQL(text).format(sql.Identifier(self._source.settings.schema))


__all__ = ["COMPONENT", "PostgresSendLedger"]
