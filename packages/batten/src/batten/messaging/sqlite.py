"""Durable messaging in one SQLite file: at-least-once, leases, settlement, deduplication.

Every transition is one immediate transaction, so competing consumers in several processes
on one machine never claim the same delivery. It is not a network broker and not the
PostgreSQL provider the contract names first.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

from batten.messaging import (
    Delivery,
    EncodedPayload,
    LeaseReceipt,
    Limits,
    MessagingError,
    OutgoingMessage,
    PublicationReceipt,
    Requirement,
    SettlementReceipt,
    message_digest,
)

__all__ = ["SqliteMessageStore"]
T = TypeVar("T")
Clock = Callable[[], datetime]
_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  resource TEXT NOT NULL, message_id TEXT NOT NULL, profile TEXT NOT NULL,
  body BLOB NOT NULL, headers TEXT NOT NULL, correlation TEXT, causation TEXT,
  digest TEXT NOT NULL, accepted_at TEXT NOT NULL, expires_at TEXT NOT NULL,
  publisher TEXT NOT NULL, PRIMARY KEY (resource, message_id));
CREATE TABLE IF NOT EXISTS deliveries (
  delivery_id TEXT PRIMARY KEY, resource TEXT NOT NULL, message_id TEXT NOT NULL,
  subscription TEXT NOT NULL, state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
  eligible_at TEXT NOT NULL, leased_until TEXT, claim_started TEXT, generation TEXT,
  settlement TEXT);
CREATE INDEX IF NOT EXISTS deliveries_ready
  ON deliveries (resource, subscription, state, eligible_at);
CREATE INDEX IF NOT EXISTS deliveries_generation ON deliveries (generation);
"""
_OPEN = "state IN ('ready', 'leased')"


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


class SqliteMessageStore:
    def __init__(self, path: Path, clock: Clock = lambda: datetime.now(UTC)) -> None:
        self._path, self._clock, self._ready = path, clock, False

    def _connect(self) -> sqlite3.Connection:
        if not self._ready:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, isolation_level=None)) as first:
                first.executescript(_SCHEMA)
            self._ready = True
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def _write(self, work: Callable[[sqlite3.Connection, datetime], T]) -> T:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                result = work(db, self._clock())
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result

    # -- publish and lookup -------------------------------------------------

    async def publish(
        self,
        requirement: Requirement,
        message: OutgoingMessage,
        publisher: str,
        limits: Limits,
    ) -> PublicationReceipt:
        digest = message_digest(message)
        idempotent = "idempotent_publish" in requirement.features

        def receipt(accepted: str, repeated: bool) -> PublicationReceipt:
            until = _time(accepted) + timedelta(milliseconds=limits.dedup_ms)
            return PublicationReceipt(
                message.message_id,
                _time(accepted),
                repeated,
                until if idempotent else None,
            )

        def work(db: sqlite3.Connection, now: datetime) -> PublicationReceipt:
            row = db.execute(
                "SELECT digest, accepted_at FROM messages WHERE resource = ? "
                "AND message_id = ?",
                (requirement.resource, message.message_id),
            ).fetchone()
            if row is not None:
                if row[0] != digest:
                    raise MessagingError("id_conflict")
                return receipt(row[1], True)
            size = len(message.payload.body)
            pending = db.execute(
                "SELECT COALESCE(SUM(LENGTH(m.body)), 0) FROM deliveries d JOIN messages m "
                "ON m.resource = d.resource AND m.message_id = d.message_id "
                f"WHERE d.resource = ? AND d.{_OPEN}",
                (requirement.resource,),
            ).fetchone()[0]
            if (
                pending + size * len(requirement.subscriptions)
                > limits.max_pending_bytes
            ):
                raise MessagingError("limit_exceeded")
            accepted = _stamp(now)
            expires = _stamp(now + timedelta(milliseconds=limits.message_retention_ms))
            db.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    requirement.resource,
                    message.message_id,
                    message.payload.profile,
                    message.payload.body,
                    json.dumps(dict(message.headers), sort_keys=True),
                    message.correlation_id,
                    message.causation_id,
                    digest,
                    accepted,
                    expires,
                    publisher,
                ),
            )
            for name in requirement.subscriptions:
                db.execute(
                    "INSERT INTO deliveries (delivery_id, resource, message_id, "
                    "subscription, state, eligible_at) VALUES (?, ?, ?, ?, 'ready', ?)",
                    (
                        uuid.uuid4().hex,
                        requirement.resource,
                        message.message_id,
                        name,
                        accepted,
                    ),
                )
            return receipt(accepted, False)

        return await asyncio.to_thread(self._write, work)

    async def lookup(
        self, requirement: Requirement, message_id: str
    ) -> PublicationReceipt | None:
        def work(db: sqlite3.Connection, now: datetime) -> PublicationReceipt | None:
            row = db.execute(
                "SELECT accepted_at FROM messages WHERE resource = ? AND message_id = ?",
                (requirement.resource, message_id),
            ).fetchone()
            if row is None:
                return None
            return PublicationReceipt(message_id, _time(row[0]), False, None)

        return await asyncio.to_thread(self._write, work)

    # -- receive ------------------------------------------------------------

    def _claim(
        self,
        db: sqlite3.Connection,
        now: datetime,
        requirement: Requirement,
        subscription: str,
        limit: int,
        visibility_ms: int,
        limits: Limits,
    ) -> tuple[Delivery, ...]:
        stamp, resource = _stamp(now), requirement.resource
        db.execute(
            f"UPDATE deliveries SET state = 'expired' WHERE resource = ? AND {_OPEN} "
            "AND message_id IN (SELECT message_id FROM messages WHERE resource = ? "
            "AND expires_at <= ?)",
            (resource, resource, stamp),
        )
        db.execute(
            "UPDATE deliveries SET state = CASE WHEN attempt >= ? THEN 'exhausted' "
            "ELSE 'ready' END, eligible_at = ? WHERE resource = ? AND state = 'leased' "
            "AND leased_until <= ?",
            (limits.max_attempts, stamp, resource, stamp),
        )
        held = db.execute(
            "SELECT COUNT(*) FROM deliveries WHERE resource = ? AND subscription = ? "
            "AND state = 'leased'",
            (resource, subscription),
        ).fetchone()[0]
        limit = min(limit, limits.max_inflight_per_owner - held)
        if limit <= 0:
            raise MessagingError("limit_exceeded")
        rows = db.execute(
            "SELECT d.delivery_id, d.attempt, m.message_id, m.profile, m.body, m.headers, "
            "m.correlation, m.causation, m.accepted_at FROM deliveries d JOIN messages m "
            "ON m.resource = d.resource AND m.message_id = d.message_id "
            "WHERE d.resource = ? AND d.subscription = ? AND d.state = 'ready' "
            "AND d.eligible_at <= ? ORDER BY d.eligible_at, d.rowid LIMIT ?",
            (resource, subscription, stamp, limit),
        ).fetchall()
        claimed = []
        until = _stamp(now + timedelta(milliseconds=visibility_ms))
        for ident, attempt, mid, profile, body, headers, corr, cause, accepted in rows:
            if attempt >= limits.max_attempts:
                db.execute(
                    "UPDATE deliveries SET state = 'exhausted' WHERE delivery_id = ?",
                    (ident,),
                )
                continue
            generation = secrets.token_urlsafe(24)
            db.execute(
                "UPDATE deliveries SET state = 'leased', attempt = attempt + 1, "
                "leased_until = ?, claim_started = ?, generation = ?, settlement = NULL "
                "WHERE delivery_id = ?",
                (until, stamp, generation, ident),
            )
            message = OutgoingMessage(
                mid,
                EncodedPayload(profile, bytes(body)),
                json.loads(headers),
                corr,
                cause,
            )
            claimed.append(
                Delivery(
                    message, subscription, ident, generation, attempt + 1,
                    _time(accepted), _time(until),
                )
            )  # fmt: skip
        return tuple(claimed)

    async def receive(
        self,
        requirement: Requirement,
        subscription: str,
        limit: int,
        wait_ms: int,
        visibility_ms: int,
        limits: Limits,
    ) -> tuple[Delivery, ...]:
        deadline = time.monotonic() + wait_ms / 1000
        while True:
            found = await asyncio.to_thread(
                self._write,
                lambda db, now: self._claim(
                    db, now, requirement, subscription, limit, visibility_ms, limits
                ),
            )
            if found or time.monotonic() >= deadline:
                return found
            await asyncio.sleep(min(0.05, max(deadline - time.monotonic(), 0)))

    # -- settle and extend --------------------------------------------------

    async def settle(
        self,
        requirement: Requirement,
        subscription: str,
        receipt: str,
        method: str,
        reason: str,
        delay_ms: int,
        limits: Limits,
    ) -> SettlementReceipt:
        states = {"ack": "acked", "retry": "retry", "reject": "rejected"}
        asked = {"method": method, "reason": reason, "delay": delay_ms}

        def work(db: sqlite3.Connection, now: datetime) -> SettlementReceipt:
            row = db.execute(
                "SELECT delivery_id, state, leased_until, settlement FROM deliveries "
                "WHERE generation = ? AND resource = ? AND subscription = ?",
                (receipt, requirement.resource, subscription),
            ).fetchone()
            if row is None:
                raise MessagingError("lease_lost")
            ident, state, leased_until, recorded = row
            stamp = _stamp(now)
            if state == "leased" and leased_until > stamp and recorded is None:
                result = {**asked, "state": states[method], "settled_at": stamp}
                new_state = "ready" if method == "retry" else states[method]
                eligible = _stamp(now + timedelta(milliseconds=delay_ms))
                db.execute(
                    "UPDATE deliveries SET state = ?, settlement = ?, eligible_at = ? "
                    "WHERE delivery_id = ?",
                    (new_state, json.dumps(result), eligible, ident),
                )
                return SettlementReceipt(ident, states[method], now)
            if recorded is None:
                raise MessagingError("lease_lost")
            first = json.loads(recorded)
            window = _time(first["settled_at"]) + timedelta(
                milliseconds=limits.recovery_ms
            )
            if window <= now:
                raise MessagingError("lease_lost")
            if {k: first[k] for k in asked} != asked:
                raise MessagingError("settlement_conflict")
            return SettlementReceipt(ident, first["state"], _time(first["settled_at"]))

        return await asyncio.to_thread(self._write, work)

    async def extend(
        self,
        requirement: Requirement,
        subscription: str,
        receipt: str,
        visibility_ms: int,
        limits: Limits,
    ) -> LeaseReceipt:
        def work(db: sqlite3.Connection, now: datetime) -> LeaseReceipt:
            row = db.execute(
                "SELECT delivery_id, state, leased_until, claim_started, settlement "
                "FROM deliveries WHERE generation = ? AND resource = ? AND subscription = ?",
                (receipt, requirement.resource, subscription),
            ).fetchone()
            stamp = _stamp(now)
            if (
                row is None
                or row[1] != "leased"
                or row[2] <= stamp
                or row[4] is not None
            ):
                raise MessagingError("lease_lost")
            ident, _, current, started, _ = row
            cap = _time(started) + timedelta(milliseconds=limits.max_claim_lifetime_ms)
            wanted = now + timedelta(milliseconds=visibility_ms)
            if wanted > cap:
                raise MessagingError("limit_exceeded")
            deadline = max(_time(current), wanted)  # never shortens
            db.execute(
                "UPDATE deliveries SET leased_until = ? WHERE delivery_id = ?",
                (_stamp(deadline), ident),
            )
            return LeaseReceipt(ident, deadline)

        return await asyncio.to_thread(self._write, work)
