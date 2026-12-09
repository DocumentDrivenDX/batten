"""Durable messaging on PostgreSQL: queues and topics with leases, settlement and deduplication.

Every transition is one short transaction against rows, never against process memory, so a
restart or a second instance loses nothing: a lease is a deadline in a row, and competing
consumers are separated by `FOR UPDATE SKIP LOCKED`. The store has no background task; a
delivery that expired, ran out of attempts or outlived its message is recognised when it is
next looked at, and `sweep`/`maintain` only make that state visible and purge old rows.

Topology (which resources and subscriptions exist) is added by `provision` and never changed
by publish or receive: a requirement that differs from what was provisioned is refused."""

from __future__ import annotations

import asyncio
import json
import random
import secrets
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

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
from batten.postgres import ConnectionSource, StoreUnavailable, database_now
from psycopg import AsyncCursor

from ._base import Clock, StoreBase, one
from ._schema import COMPONENT, OPEN, MaintenanceReport, topology_digest
from ._stage import StageTarget

MAX_POLL_S = 1.0


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


class PostgresMessageStore(StoreBase):
    """`messaging.Store` over the family's connection source, for one deployment scope."""

    durable = True

    def __init__(
        self,
        source: ConnectionSource,
        scope: str,
        *,
        poll_interval_ms: int = 100,
        clock: Clock | None = None,
    ) -> None:
        super().__init__(source, scope, clock, poll_interval_ms)

    @property
    def stage_target(self) -> StageTarget:
        return StageTarget(self._source.settings.schema, self._scope)

    # -- topology -----------------------------------------------------------------

    async def provision(self, requirements: Sequence[Requirement]) -> None:
        """Add the resources and subscriptions the requirements declare. Never changes or
        removes anything: a resource already provisioned with another topology is refused."""

        async def work(cur: AsyncCursor[Any]) -> None:
            for r in requirements:
                digest = topology_digest(r)
                await cur.execute(
                    self._q(
                        "INSERT INTO {s}.messaging_resources (scope, resource, topology)"
                        " VALUES (%s, %s, %s) ON CONFLICT DO NOTHING"
                    ),
                    (self._scope, r.resource, digest),
                )
                if await self._topology(cur, r.resource) != digest:
                    raise ValueError(f"messaging topology differs: {r.resource}")
                for name in r.subscriptions:
                    await cur.execute(
                        self._q(
                            "INSERT INTO {s}.messaging_subscriptions"
                            " (scope, resource, subscription) VALUES (%s, %s, %s)"
                            " ON CONFLICT DO NOTHING"
                        ),
                        (self._scope, r.resource, name),
                    )

        await self._source.run(work)

    async def prepare(self, requirements: Sequence[Requirement]) -> None:
        """Read-only: refuse unless every requirement matches the provisioned topology."""

        async def work(cur: AsyncCursor[Any]) -> list[str]:
            return [
                r.resource
                for r in requirements
                if await self._topology(cur, r.resource) != topology_digest(r)
            ]

        wrong = await self._source.run(work)
        if wrong:
            raise ValueError(f"messaging topology differs: {wrong[0]}")

    async def _topology(self, cur: AsyncCursor[Any], resource: str) -> str | None:
        await cur.execute(
            self._q(
                "SELECT topology FROM {s}.messaging_resources"
                " WHERE scope = %s AND resource = %s"
            ),
            (self._scope, resource),
        )
        row = await cur.fetchone()
        return None if row is None else str(row[0])

    # -- publish and lookup -------------------------------------------------------

    async def publish(
        self,
        requirement: Requirement,
        message: OutgoingMessage,
        publisher: str,
        limits: Limits,
    ) -> PublicationReceipt:
        digest = message_digest(message)
        size = len(message.payload.body)
        idempotent = "idempotent_publish" in requirement.features
        headers = json.dumps(dict(message.headers), sort_keys=True)

        def receipt(accepted: datetime, repeated: bool) -> PublicationReceipt:
            until = accepted + timedelta(milliseconds=limits.dedup_ms)
            return PublicationReceipt(
                message.message_id, accepted, repeated, until if idempotent else None
            )

        async def work(cur: AsyncCursor[Any]) -> PublicationReceipt:
            now = await database_now(cur, self._clock)
            expires = now + timedelta(milliseconds=limits.message_retention_ms)
            # The resource row is locked and bumped before anything else, so a publish
            # that commits while a SERIALIZABLE action ran conflicts (40001) with that
            # action instead of hiding from its pending-byte sum.
            await cur.execute(
                self._q(
                    "UPDATE {s}.messaging_resources SET publish_seq = publish_seq + 1"
                    " WHERE scope = %s AND resource = %s RETURNING topology"
                ),
                (self._scope, requirement.resource),
            )
            locked = await cur.fetchone()
            if locked is None or locked[0] != topology_digest(requirement):
                raise MessagingError("binding_changed")
            await cur.execute(
                self._q(
                    "INSERT INTO {s}.messaging_messages (scope, resource, message_id,"
                    " profile, body, headers, correlation, causation, digest,"
                    " accepted_at, expires_at, publisher)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT DO NOTHING RETURNING accepted_at"
                ),
                (
                    self._scope,
                    requirement.resource,
                    message.message_id,
                    message.payload.profile,
                    message.payload.body,
                    headers,
                    message.correlation_id,
                    message.causation_id,
                    digest,
                    now,
                    expires,
                    publisher,
                ),
            )
            if await cur.fetchone() is None:
                await cur.execute(
                    self._q(
                        "SELECT digest, accepted_at FROM {s}.messaging_messages"
                        " WHERE scope = %s AND resource = %s AND message_id = %s"
                    ),
                    (self._scope, requirement.resource, message.message_id),
                )
                found = await cur.fetchone()
                if found is None:  # deleted between the two statements
                    raise StoreUnavailable
                if found[0] != digest:
                    raise MessagingError("id_conflict")
                return receipt(found[1], True)
            await cur.execute(
                self._q(
                    "SELECT COALESCE(SUM(payload_bytes), 0)::bigint"
                    " FROM {s}.messaging_deliveries WHERE scope = %s AND resource = %s"
                    " AND " + OPEN + " AND expires_at > %s"
                    " AND NOT (attempt >= %s AND visible_at <= %s)"
                ),
                (
                    self._scope,
                    requirement.resource,
                    now,
                    limits.max_attempts,
                    now,
                ),
            )
            pending = (await one(cur))[0]
            if (
                pending + size * len(requirement.subscriptions)
                > limits.max_pending_bytes
            ):
                raise MessagingError("limit_exceeded")
            await cur.execute(
                self._q(
                    "INSERT INTO {s}.messaging_deliveries (delivery_id, scope, resource,"
                    " message_id, subscription, state, visible_at, payload_bytes,"
                    " expires_at)"
                    " SELECT replace(gen_random_uuid()::text, '-', ''), scope, resource,"
                    " %s, subscription, 'ready', %s, %s, %s"
                    " FROM {s}.messaging_subscriptions WHERE scope = %s AND resource = %s"
                ),
                (
                    message.message_id,
                    now,
                    size,
                    expires,
                    self._scope,
                    requirement.resource,
                ),
            )
            if cur.rowcount != len(requirement.subscriptions):
                raise MessagingError("binding_changed")
            return receipt(now, False)

        return await self._call(work)

    async def lookup(
        self, requirement: Requirement, message_id: str
    ) -> PublicationReceipt | None:
        async def work(cur: AsyncCursor[Any]) -> PublicationReceipt | None:
            await cur.execute(
                self._q(
                    "SELECT accepted_at FROM {s}.messaging_messages"
                    " WHERE scope = %s AND resource = %s AND message_id = %s"
                ),
                (self._scope, requirement.resource, message_id),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            return PublicationReceipt(message_id, row[0], False, None)

        return await self._call(work)

    # -- receive ------------------------------------------------------------------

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
        interval = self._poll
        while True:
            await self._sweep_due(requirement.resource, limits)
            found = await self._call(
                lambda cur: self._claim(
                    cur, requirement, subscription, limit, visibility_ms, limits
                )
            )
            remaining = deadline - time.monotonic()
            if found or remaining <= 0:
                return found
            await asyncio.sleep(min(interval * random.uniform(0.8, 1.2), remaining))
            interval = min(interval * 1.5, max(MAX_POLL_S, self._poll))

    async def _claim(
        self,
        cur: AsyncCursor[Any],
        requirement: Requirement,
        subscription: str,
        limit: int,
        visibility_ms: int,
        limits: Limits,
    ) -> tuple[Delivery, ...]:
        now = await database_now(cur, self._clock)
        key = (self._scope, requirement.resource, subscription)
        # The subscription row is a mutex, so the in-flight count below is exact.
        await cur.execute(
            self._q(
                "SELECT 1 FROM {s}.messaging_subscriptions WHERE scope = %s"
                " AND resource = %s AND subscription = %s FOR UPDATE"
            ),
            key,
        )
        if await cur.fetchone() is None:
            raise MessagingError("binding_changed")
        await cur.execute(
            self._q(
                "SELECT count(*) FROM {s}.messaging_deliveries WHERE scope = %s"
                " AND resource = %s AND subscription = %s AND state = 'leased'"
                " AND visible_at > %s"
            ),
            (*key, now),
        )
        room = min(limit, limits.max_inflight_per_owner - (await one(cur))[0])
        if room <= 0:
            raise MessagingError("limit_exceeded")
        await cur.execute(
            self._q(
                "SELECT delivery_id FROM {s}.messaging_deliveries WHERE scope = %s"
                " AND resource = %s AND subscription = %s AND " + OPEN + ""
                " AND visible_at <= %s AND attempt < %s AND expires_at > %s"
                " ORDER BY visible_at, seq LIMIT %s FOR UPDATE SKIP LOCKED"
            ),
            (*key, now, limits.max_attempts, now, room),
        )
        ids = [row[0] for row in await cur.fetchall()]
        if not ids:
            return ()
        until = now + timedelta(milliseconds=visibility_ms)
        tokens = [secrets.token_urlsafe(24) for _ in ids]
        await cur.execute(
            self._q(
                "WITH u AS (UPDATE {s}.messaging_deliveries d SET state = 'leased',"
                " attempt = d.attempt + 1, visible_at = %s, claim_started = %s,"
                " generation = t.g, settlement = NULL, settled_at = NULL"
                " FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS t(id, g, n)"
                " WHERE d.delivery_id = t.id"
                " RETURNING d.delivery_id, d.attempt, d.visible_at, d.generation,"
                " d.scope, d.resource, d.message_id, t.n)"
                " SELECT u.delivery_id, u.attempt, u.visible_at, u.generation,"
                " m.message_id, m.profile, m.body, m.headers, m.correlation,"
                " m.causation, m.accepted_at FROM u JOIN {s}.messaging_messages m"
                " ON m.scope = u.scope AND m.resource = u.resource"
                " AND m.message_id = u.message_id ORDER BY u.n"
            ),
            (until, now, ids, tokens),
        )
        return tuple(
            Delivery(
                OutgoingMessage(
                    r[4],
                    EncodedPayload(r[5], bytes(r[6])),
                    json.loads(r[7]),
                    r[8],
                    r[9],
                ),
                subscription,
                r[0],
                r[3],
                r[1],
                r[10],
                r[2],
            )
            for r in await cur.fetchall()
        )

    # -- settle and extend --------------------------------------------------------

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

        async def work(cur: AsyncCursor[Any]) -> SettlementReceipt:
            now = await database_now(cur, self._clock)
            row = await self._locked(cur, requirement, subscription, receipt)
            ident, state, visible, recorded = row[0], row[1], row[2], row[3]
            if state == "leased" and visible > now and recorded is None:
                result = {**asked, "state": states[method], "settled_at": _stamp(now)}
                terminal = method != "retry"
                await cur.execute(
                    self._q(
                        "UPDATE {s}.messaging_deliveries SET state = %s, settlement = %s,"
                        " visible_at = %s, settled_at = %s WHERE delivery_id = %s"
                    ),
                    (
                        "ready" if method == "retry" else states[method],
                        json.dumps(result),
                        None if terminal else now + timedelta(milliseconds=delay_ms),
                        now if terminal else None,
                        ident,
                    ),
                )
                return SettlementReceipt(ident, states[method], now)
            if recorded is None:
                raise MessagingError("lease_lost")
            first = json.loads(recorded)
            settled = datetime.fromisoformat(first["settled_at"])
            if settled + timedelta(milliseconds=limits.recovery_ms) <= now:
                raise MessagingError("lease_lost")
            if {k: first[k] for k in asked} != asked:
                raise MessagingError("settlement_conflict")
            return SettlementReceipt(ident, first["state"], settled)

        return await self._call(work)

    async def extend(
        self,
        requirement: Requirement,
        subscription: str,
        receipt: str,
        visibility_ms: int,
        limits: Limits,
    ) -> LeaseReceipt:
        async def work(cur: AsyncCursor[Any]) -> LeaseReceipt:
            now = await database_now(cur, self._clock)
            row = await self._locked(cur, requirement, subscription, receipt)
            ident, state, visible, recorded, started = row
            if state != "leased" or visible <= now or recorded is not None:
                raise MessagingError("lease_lost")
            cap = started + timedelta(milliseconds=limits.max_claim_lifetime_ms)
            wanted = now + timedelta(milliseconds=visibility_ms)
            if wanted > cap:
                raise MessagingError("limit_exceeded")
            deadline = max(visible, wanted)  # never shortens
            await cur.execute(
                self._q(
                    "UPDATE {s}.messaging_deliveries SET visible_at = %s"
                    " WHERE delivery_id = %s"
                ),
                (deadline, ident),
            )
            return LeaseReceipt(ident, deadline)

        return await self._call(work)

    async def _locked(
        self,
        cur: AsyncCursor[Any],
        requirement: Requirement,
        subscription: str,
        receipt: str,
    ) -> Any:
        await cur.execute(
            self._q(
                "SELECT delivery_id, state, visible_at, settlement, claim_started"
                " FROM {s}.messaging_deliveries WHERE generation = %s AND scope = %s"
                " AND resource = %s AND subscription = %s FOR UPDATE"
            ),
            (receipt, self._scope, requirement.resource, subscription),
        )
        row = await cur.fetchone()
        if row is None:
            raise MessagingError("lease_lost")
        return row


__all__ = ["COMPONENT", "MaintenanceReport", "PostgresMessageStore"]
