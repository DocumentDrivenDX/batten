"""The permission ledger on PostgreSQL, with a keyed MAC on every row.

The hash chain is an unkeyed SHA-256, so anyone who can insert rows can extend it with a
validly chained forged approval. Each event and the head row therefore carry an
HMAC-SHA256 under a key that is held outside the database (`BATTEN_LEDGER_KEY`)."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, LiteralString

from batten.permissions import Event, PermissionsError, canonical, digest
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
)
from psycopg import AsyncCursor, sql

MIN_KEY_BYTES = 32
EVENT_TAG = "batten.permission-event/1"
HEAD_TAG = "batten.permission-head/1"

CREATE_HEADS = (
    "CREATE TABLE {schema}.permission_heads ("
    ' ledger text COLLATE "C" PRIMARY KEY, seq bigint NOT NULL CHECK (seq >= 0),'
    " hash text NOT NULL, key_id text NOT NULL, mac text NOT NULL)"
)
CREATE_EVENTS = (
    "CREATE TABLE {schema}.permission_events ("
    ' ledger text COLLATE "C" NOT NULL, seq bigint NOT NULL CHECK (seq >= 1),'
    " at text NOT NULL, kind text NOT NULL, subject text NOT NULL, actor text NOT NULL,"
    " body text NOT NULL, previous_hash text NOT NULL, hash text NOT NULL,"
    " key_id text NOT NULL, mac text NOT NULL,"
    " PRIMARY KEY (ledger, seq))"
)

COMPONENT = Component(
    "permissions",
    (
        Migration(
            1,
            (CREATE_HEADS, CREATE_EVENTS),
            (Grant("permission_heads", ("SELECT", "INSERT", "UPDATE")),),
            additive=False,
            append_only=("permission_events",),
        ),
    ),
)


def key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:16]


@dataclass(frozen=True)
class LedgerKeys:
    """`current` signs; `retired` keys only verify, for a later rotation."""

    current: bytes = field(repr=False)
    retired: tuple[bytes, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if len(self.current) < MIN_KEY_BYTES or any(
            len(k) < MIN_KEY_BYTES for k in self.retired
        ):
            raise ValueError("ledger key shorter than 32 bytes")

    @property
    def current_id(self) -> str:
        return key_id(self.current)

    def find(self, identifier: str) -> bytes | None:
        for key in (self.current, *self.retired):
            if key_id(key) == identifier:
                return key
        return None


def _mac(key: bytes, parts: list[object]) -> str:
    return hmac.new(key, canonical(parts).encode(), hashlib.sha256).hexdigest()


def event_mac(key: bytes, ledger: str, row: Sequence[object]) -> str:
    """`row` is seq, at, kind, subject, actor, body text, previous_hash, hash."""
    return _mac(key, [EVENT_TAG, ledger, *row])


def head_mac(key: bytes, ledger: str, seq: int, hash: str) -> str:
    return _mac(key, [HEAD_TAG, ledger, seq, hash])


def _integrity() -> PermissionsError:
    return PermissionsError("ledger_unavailable", "integrity")


class PostgresEventStore:
    """`permissions.Store` over the family's connection source. A database failure is
    `ledger_unavailable` (also for an ambiguous commit: `Ledger` recomputes from re-read
    state). A MAC, chain, gap or head check that fails is `ledger_unavailable` with detail
    `integrity`."""

    durable: ClassVar[bool] = True

    def __init__(
        self, source: ConnectionSource, ledger: str = "default", *, keys: LedgerKeys
    ) -> None:
        self._source, self._ledger, self._keys = source, ledger, keys
        self._seen = 0

    # -- read ---------------------------------------------------------------------

    async def read(self, after: int, limit: int) -> Sequence[Event]:
        async def work(cur: AsyncCursor[Any]) -> tuple[Any, list[Any], bool]:
            head = await self._head(cur)
            if head is None:
                await cur.execute(
                    self._q(
                        "SELECT 1 FROM {}.permission_events WHERE ledger = %s LIMIT 1"
                    ),
                    (self._ledger,),
                )
                if await cur.fetchone() is None:
                    return None, [], False
                # Each statement takes its own snapshot, so the first append can commit
                # between the two: events and their head commit together, so a later
                # statement sees the head too. Still none means events without a head.
                head = await self._head(cur)
                if head is None:
                    return None, [], True
            await cur.execute(
                self._q(
                    "SELECT seq, at, kind, subject, actor, body, previous_hash, hash,"
                    " key_id, mac FROM {}.permission_events"
                    " WHERE ledger = %s AND seq > %s AND seq <= %s ORDER BY seq LIMIT %s"
                ),
                (self._ledger, after, head[0], limit),
            )
            return head, await cur.fetchall(), False

        # The newest head seen before this read began: a read that started later must not see
        # less. Reads that overlap on this instance may finish in any order, so what other
        # reads record while this one runs is not a floor for it.
        floor = self._seen
        try:
            head, rows, orphaned = await self._source.run(work)
        except StoreUnavailable:
            raise PermissionsError("ledger_unavailable") from None
        if orphaned:
            raise _integrity()
        if head is None:
            return []
        return self._verified(head, rows, after, limit, floor)

    def _verified(
        self, head: Any, rows: list[Any], after: int, limit: int, floor: int
    ) -> list[Event]:
        seq, hash = self._check_head(head)
        if seq < after or seq < floor:
            raise _integrity()
        events: list[Event] = []
        expected = after
        for row in rows:
            expected += 1
            if row[0] != expected:
                raise _integrity()
            key = self._keys.find(row[8])
            if key is None or not hmac.compare_digest(
                event_mac(key, self._ledger, row[:8]), row[9]
            ):
                raise _integrity()
            try:
                body = json.loads(row[5])
            except ValueError:
                raise _integrity() from None
            events.append(
                Event(row[0], row[1], row[2], row[3], row[4], body, row[6], row[7])
            )
        if len(rows) < limit and (
            expected != seq or (events and events[-1].hash != hash)
        ):
            raise _integrity()
        self._seen = max(self._seen, seq)
        return events

    def _check_head(self, head: Any) -> tuple[int, str]:
        seq, hash, identifier, mac = head
        key = self._keys.find(identifier)
        if key is None or not hmac.compare_digest(
            head_mac(key, self._ledger, seq, hash), mac
        ):
            raise _integrity()
        return seq, hash

    # -- append -------------------------------------------------------------------

    async def append(self, expected: int, events: Sequence[Event]) -> None:
        if not events or [e.seq for e in events] != list(
            range(expected + 1, expected + 1 + len(events))
        ):
            raise PermissionsError("approval_conflict")
        bodies = [canonical(e.body) for e in events]

        async def work(cur: AsyncCursor[Any]) -> str | None:
            return await self._append(cur, expected, events, bodies)

        try:
            refused = await self._source.run(work)
        except StoreUnavailable:
            raise PermissionsError("ledger_unavailable") from None
        if refused == "conflict":
            raise PermissionsError("approval_conflict")
        if refused == "chain":
            raise PermissionsError("invalid_request", "chain")
        if refused == "integrity":
            raise _integrity()

    async def _append(
        self,
        cur: AsyncCursor[Any],
        expected: int,
        events: Sequence[Event],
        bodies: list[str],
    ) -> str | None:
        """One transaction: lock the head, re-check the chain from it, insert the events
        with their MACs and move the head. Returns the refusal, or None."""
        key, identifier = self._keys.current, self._keys.current_id
        if expected == 0:
            await cur.execute(
                self._q(
                    "INSERT INTO {}.permission_heads (ledger, seq, hash, key_id, mac)"
                    " VALUES (%s, 0, '', %s, %s) ON CONFLICT DO NOTHING"
                ),
                (self._ledger, identifier, head_mac(key, self._ledger, 0, "")),
            )
        await cur.execute(
            self._q(
                "SELECT seq, hash, key_id, mac FROM {}.permission_heads"
                " WHERE ledger = %s FOR UPDATE"
            ),
            (self._ledger,),
        )
        head = await cur.fetchone()
        if head is None:
            return "conflict" if expected else "integrity"
        if head[0] != expected:
            return "conflict"
        try:
            _, previous = self._check_head(head)
        except PermissionsError:
            return "integrity"
        for e, body in zip(events, bodies, strict=True):
            fields = [previous, e.seq, e.at, e.kind, e.subject, e.actor, e.body]
            if digest(fields) != e.hash:
                return "chain"
            previous = e.hash
            await self._insert(cur, e, body)
        last = events[-1]
        await cur.execute(
            self._q(
                "UPDATE {}.permission_heads SET seq = %s, hash = %s, key_id = %s,"
                " mac = %s WHERE ledger = %s"
            ),
            (
                last.seq,
                last.hash,
                identifier,
                head_mac(key, self._ledger, last.seq, last.hash),
                self._ledger,
            ),
        )
        return None

    async def _insert(self, cur: AsyncCursor[Any], e: Event, body: str) -> None:
        row = (e.seq, e.at, e.kind, e.subject, e.actor, body, e.previous_hash, e.hash)
        await cur.execute(
            self._q(
                "INSERT INTO {}.permission_events (ledger, seq, at, kind, subject,"
                " actor, body, previous_hash, hash, key_id, mac)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            ),
            (
                self._ledger,
                *row,
                self._keys.current_id,
                event_mac(self._keys.current, self._ledger, row),
            ),
        )

    # -- statements ---------------------------------------------------------------

    def _q(self, text: LiteralString) -> Any:
        return sql.SQL(text).format(sql.Identifier(self._source.settings.schema))

    async def _head(self, cur: AsyncCursor[Any]) -> Any:
        await cur.execute(
            self._q(
                "SELECT seq, hash, key_id, mac FROM {}.permission_heads WHERE ledger = %s"
            ),
            (self._ledger,),
        )
        return await cur.fetchone()


__all__ = ["COMPONENT", "LedgerKeys", "PostgresEventStore"]
