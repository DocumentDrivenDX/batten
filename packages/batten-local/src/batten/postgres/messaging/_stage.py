"""Staging messages inside a transaction the caller owns (CONTRACT-007 `transactional_publish`).

The action host holds one synchronous psycopg transaction. `stage_sync` writes a message and its
deliveries on that connection and never commits. A failure poisons the transaction and aborts the
PostgreSQL transaction, so the business writes cannot commit without the staged messages."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import psycopg
from batten.messaging import (
    Limits,
    MessagingError,
    OutgoingMessage,
    Requirement,
    message_digest,
)

from ._schema import OPEN, topology_digest

if TYPE_CHECKING:
    from ._store import PostgresMessageStore

MAX_MESSAGES_CEILING = 500
MAX_BYTES_CEILING = 4_194_304


@dataclass(frozen=True)
class StageLimits:
    max_messages_per_action: int = 100
    max_bytes_per_action: int = 1_048_576

    def __post_init__(self) -> None:
        if not (
            1 <= self.max_messages_per_action <= MAX_MESSAGES_CEILING
            and 1 <= self.max_bytes_per_action <= MAX_BYTES_CEILING
        ):
            raise MessagingError("invalid_request")


@dataclass(frozen=True)
class StagedPublication:
    message_id: str  # not an acceptance receipt


class PostgresTransaction:
    """The `TransactionContext` for one host-owned action transaction."""

    def __init__(
        self,
        issuer: StageIssuer,
        connection: psycopg.Connection[Any],
        *,
        actor: str,
        expires_at: float,
    ) -> None:
        self._issuer, self._connection = issuer, connection
        self.actor, self._expires_at = actor, expires_at
        self.poisoned = False
        self.messages = self.bytes = 0
        self.locked: frozenset[str] = frozenset()

    def _usable(self, now: float) -> psycopg.Connection[Any]:
        if (
            self.poisoned
            or now >= self._expires_at
            or self._connection.info.transaction_status
            != psycopg.pq.TransactionStatus.INTRANS
        ):
            raise MessagingError("transaction_invalid")
        return self._connection


class StageIssuer:
    """Built once at admission; it issues contexts only for its own store."""

    def __init__(self, store: PostgresMessageStore) -> None:
        self._store = store

    def open(
        self, connection: psycopg.Connection[Any], *, actor: str, deadline: float
    ) -> PostgresTransaction:
        """`deadline` is a monotonic-clock instant the context stops being usable."""
        return PostgresTransaction(self, connection, actor=actor, expires_at=deadline)

    def owns(self, store: object) -> bool:
        return store is self._store


def lock_resources_sync(
    store: PostgresMessageStore,
    transaction: PostgresTransaction,
    requirements: Sequence[Requirement],
    clock: float,
) -> None:
    """Lock and bump the distinct target resource rows in sorted order, before any staging."""
    connection = _checked(store, transaction, clock)
    ordered = sorted({r.resource: r for r in requirements}.items())
    try:
        for resource, requirement in ordered:
            row = connection.execute(
                store._q(
                    "UPDATE {s}.messaging_resources SET publish_seq = publish_seq + 1"
                    " WHERE scope = %s AND resource = %s RETURNING topology"
                ),
                (store._scope, resource),
            ).fetchone()
            if row is None or row[0] != topology_digest(requirement):
                raise MessagingError("binding_changed")
    except MessagingError:
        _poison(transaction, connection)
        raise
    except psycopg.Error:
        transaction.poisoned = True
        raise
    transaction.locked = frozenset(r for r, _ in ordered)


def stage_sync(
    store: PostgresMessageStore,
    transaction: PostgresTransaction,
    requirement: Requirement,
    message: OutgoingMessage,
    limits: Limits,
    stage_limits: StageLimits,
    clock: float,
    publisher: str,
) -> StagedPublication:
    """Write `message` and one delivery per subscription on the action's connection."""
    connection = _checked(store, transaction, clock)
    try:
        return _stage(
            store,
            connection,
            transaction,
            requirement,
            message,
            limits,
            stage_limits,
            publisher,
        )
    except MessagingError:
        _poison(transaction, connection)
        raise
    except psycopg.Error:
        transaction.poisoned = True  # the driver already aborted the transaction
        raise


def _checked(
    store: PostgresMessageStore, transaction: PostgresTransaction, clock: float
) -> psycopg.Connection[Any]:
    if not transaction._issuer.owns(store):
        raise MessagingError("transaction_invalid")
    try:
        return transaction._usable(clock)
    except MessagingError:
        transaction.poisoned = True
        raise


def _poison(
    transaction: PostgresTransaction, connection: psycopg.Connection[Any]
) -> None:
    """Mark the context unusable and make the enclosing transaction unable to commit."""
    transaction.poisoned = True
    try:
        connection.execute("SELECT 1 / 0")
    except psycopg.Error:
        pass


def _stage(
    store: PostgresMessageStore,
    connection: psycopg.Connection[Any],
    transaction: PostgresTransaction,
    requirement: Requirement,
    message: OutgoingMessage,
    limits: Limits,
    stage_limits: StageLimits,
    publisher: str,
) -> StagedPublication:
    if requirement.resource not in transaction.locked:
        raise MessagingError("transaction_invalid")
    size = len(message.payload.body)
    if (
        size > limits.max_payload_bytes
        or len(message.headers) > limits.max_headers
        or sum(len(k) + len(v) for k, v in message.headers.items())
        > limits.max_header_bytes
    ):
        raise MessagingError("limit_exceeded")
    digest = message_digest(message)
    now = connection.execute("SELECT clock_timestamp()").fetchone()
    assert now is not None
    accepted = now[0]
    expires = accepted + timedelta(milliseconds=limits.message_retention_ms)
    inserted = connection.execute(
        store._q(
            "INSERT INTO {s}.messaging_messages (scope, resource, message_id, profile,"
            " body, headers, correlation, causation, digest, accepted_at, expires_at,"
            " publisher) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT DO NOTHING RETURNING accepted_at"
        ),
        (
            store._scope,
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
    ).fetchone()
    if inserted is None:
        found = connection.execute(
            store._q(
                "SELECT digest FROM {s}.messaging_messages"
                " WHERE scope = %s AND resource = %s AND message_id = %s"
            ),
            (store._scope, requirement.resource, message.message_id),
        ).fetchone()
        if found is None or found[0] != digest:
            raise MessagingError("id_conflict")
        return StagedPublication(message.message_id)
    if (
        transaction.messages + 1 > stage_limits.max_messages_per_action
        or transaction.bytes + size > stage_limits.max_bytes_per_action
    ):
        raise MessagingError("limit_exceeded")
    pending = connection.execute(
        store._q(
            "SELECT COALESCE(SUM(payload_bytes), 0)::bigint"
            " FROM {s}.messaging_deliveries WHERE scope = %s AND resource = %s"
            " AND " + OPEN + " AND expires_at > %s"
            " AND NOT (attempt >= %s AND visible_at <= %s)"
        ),
        (store._scope, requirement.resource, accepted, limits.max_attempts, accepted),
    ).fetchone()
    assert pending is not None
    if pending[0] + size * len(requirement.subscriptions) > limits.max_pending_bytes:
        raise MessagingError("limit_exceeded")
    cursor = connection.execute(
        store._q(
            "INSERT INTO {s}.messaging_deliveries (delivery_id, scope, resource,"
            " message_id, subscription, state, visible_at, payload_bytes, expires_at)"
            " SELECT replace(gen_random_uuid()::text, '-', ''), scope, resource, %s,"
            " subscription, 'ready', %s, %s, %s"
            " FROM {s}.messaging_subscriptions WHERE scope = %s AND resource = %s"
        ),
        (
            message.message_id,
            accepted,
            size,
            expires,
            store._scope,
            requirement.resource,
        ),
    )
    if cursor.rowcount != len(requirement.subscriptions):
        raise MessagingError("binding_changed")
    transaction.messages += 1
    transaction.bytes += size
    return StagedPublication(message.message_id)
