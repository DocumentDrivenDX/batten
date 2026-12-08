"""Staging a worker's `emit` effects (CONTRACT-913) in the action's own transaction.

The local host keeps the outbox in the same PostgreSQL database as `app_data`, so staging shares
the transaction of the business writes and the keyed receipt. `install` creates the messaging
tables from the store's own migrations and pairs the two installations with one nonce; `verify`
refuses to run staged actions unless both sides still show it. Message and causation ids are
derived here from the caller key and the effect ordinal; a worker never chooses them."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Mapping, Sequence
from typing import Any, LiteralString, cast

import psycopg
from batten.messaging import (
    EncodedPayload,
    Limits,
    MessagingError,
    OutgoingMessage,
    Requirement,
)
from batten.postgres.messaging import (
    COMPONENT,
    StageIssuer,
    StageLimitExceeded,
    StageLimits,
    StageTarget,
    lock_resources_sync,
    stage_sync,
    topology_digest,
)

SCHEMA = "batten_messaging"
SCOPE = "local"
TARGET = StageTarget(SCHEMA, SCOPE)
ACTION_SECONDS = 20.0
_GRANTS = (
    ("messaging_resources", "SELECT, UPDATE"),
    ("messaging_subscriptions", "SELECT"),
    ("messaging_messages", "SELECT, INSERT"),
    ("messaging_deliveries", "SELECT, INSERT"),
    ("messaging_installation", "SELECT"),
)


class StageRejected(Exception):
    """A per-action message cap was exceeded at `ordinal`; a recordable business rejection."""

    def __init__(self, ordinal: int) -> None:
        super().__init__("per-action message limit")
        self.ordinal = ordinal


def requirements(channels: Mapping[str, Mapping[str, Any]]) -> dict[str, Requirement]:
    return {
        name: Requirement(
            declared["resource"],
            declared["mode"],
            tuple(declared["subscriptions"]),
            (declared["profile"],),
            frozenset({"publish"}),
            frozenset(),
        )
        for name, declared in channels.items()
    }


def message_ids(operation: str, actor: str, key: str, ordinal: int) -> tuple[str, str]:
    """`(message_id, causation_id)`: stable across retries, distinct across actions and effects."""

    def digest(domain: str, *parts: object) -> str:
        text = json.dumps([domain, operation, actor, key, *parts])
        return hashlib.sha256(text.encode()).hexdigest()

    return digest("batten.emit.message/1", ordinal), digest("batten.emit.causation/1")


def install(
    connection: psycopg.Connection[Any], channels: Mapping[str, Mapping[str, Any]]
) -> None:
    """Create the outbox beside `app_data` and pair it with the guard schema by one nonce."""
    connection.execute(f"CREATE SCHEMA {SCHEMA}")
    for migration in COMPONENT.migrations:
        for statement in migration.statements:
            connection.execute(
                cast(LiteralString, statement.replace("{schema}", SCHEMA))
            )
    nonce = secrets.token_hex(16)
    connection.execute(
        f"INSERT INTO {SCHEMA}.messaging_installation (messaging_nonce) VALUES (%s)",
        (nonce,),
    )
    connection.execute(
        "CREATE TABLE batten_guard.installation (id boolean PRIMARY KEY DEFAULT TRUE"
        " CHECK (id), messaging_nonce text NOT NULL)"
    )
    connection.execute(
        "INSERT INTO batten_guard.installation (messaging_nonce) VALUES (%s)", (nonce,)
    )
    connection.execute(
        "GRANT SELECT ON batten_guard.installation TO batten_guard_runner"
    )
    connection.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO batten_guard_runner")
    for table, privileges in _GRANTS:
        connection.execute(
            f"GRANT {privileges} ON {SCHEMA}.{table} TO batten_guard_runner"
        )
    resources = {r.resource: r for r in requirements(channels).values()}
    for resource, requirement in resources.items():
        connection.execute(
            f"INSERT INTO {SCHEMA}.messaging_resources (scope, resource, topology)"
            " VALUES (%s, %s, %s)",
            (SCOPE, resource, topology_digest(requirement)),
        )
        for subscription in requirement.subscriptions:
            connection.execute(
                f"INSERT INTO {SCHEMA}.messaging_subscriptions"
                " (scope, resource, subscription) VALUES (%s, %s, %s)",
                (SCOPE, resource, subscription),
            )


def verify(connection: psycopg.Connection[Any]) -> None:
    """Raise `ValueError` unless the guard schema and the outbox show the same nonce."""
    try:
        guard = connection.execute(
            "SELECT messaging_nonce FROM batten_guard.installation"
        ).fetchone()
        store = connection.execute(
            f"SELECT messaging_nonce FROM {SCHEMA}.messaging_installation"
        ).fetchone()
    except psycopg.Error:
        raise ValueError("the outbox is not installed beside app_data") from None
    if guard is None or store is None or guard[0] != store[0]:
        raise ValueError("the outbox is not the installation this host proved")


def stage_all(
    connection: psycopg.Connection[Any],
    channels: Mapping[str, Mapping[str, Any]],
    messages: Sequence[Mapping[str, Any]],
    *,
    operation: str,
    actor: str,
    key: str,
    limits: StageLimits = StageLimits(),
) -> list[dict[str, str]]:
    """Stage every message on `connection`; the receipt records `{channel, message_id}`."""
    if not messages:
        return []
    needs = requirements(channels)
    issuer = StageIssuer(TARGET)
    started = time.monotonic()
    transaction = issuer.open(
        connection, actor=actor, deadline=started + ACTION_SECONDS
    )
    lock_resources_sync(
        TARGET, transaction, [needs[m["channel"]] for m in messages], started
    )
    staged: list[dict[str, str]] = []
    for ordinal, message in enumerate(messages):
        requirement = needs[message["channel"]]
        message_id, causation_id = message_ids(operation, actor, key, ordinal)
        body = json.dumps(
            message["payload"], sort_keys=True, separators=(",", ":")
        ).encode()
        outgoing = OutgoingMessage(
            message_id,
            EncodedPayload(requirement.profiles[0], body),
            message.get("headers", {}),
            message.get("correlation_id"),
            causation_id,
        )
        try:
            stage_sync(
                TARGET,
                transaction,
                requirement,
                outgoing,
                Limits(),
                limits,
                time.monotonic(),
                actor,
            )
        except StageLimitExceeded:
            raise StageRejected(ordinal) from None
        staged.append({"channel": message["channel"], "message_id": message_id})
    return staged


__all__ = [
    "MessagingError",
    "StageRejected",
    "install",
    "message_ids",
    "stage_all",
    "verify",
]
