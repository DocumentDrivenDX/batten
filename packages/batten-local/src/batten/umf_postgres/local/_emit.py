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
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, LiteralString, cast

import psycopg
from batten.messaging import (
    EncodedPayload,
    Limits,
    MessagingError,
    OutgoingMessage,
    Requirement,
    parse_requirements,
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
from psycopg import sql

SCHEMA = "batten_messaging"
SCOPE = "local"
TARGET = StageTarget(SCHEMA, SCOPE)
RUNTIME = f"{SCHEMA}_runtime"
ACTION_SECONDS = 20.0
_GRANTS = (
    ("messaging_resources", "SELECT, UPDATE (publish_seq)"),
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


INTERFACE = "batten.messaging.channels/1"


def requirements(channels: Mapping[str, Mapping[str, Any]]) -> dict[str, Requirement]:
    """One checked requirement per channel, by the rules `batten.messaging` applies to a
    declared requirement (a queue has the one `work` subscription, a topic of several needs
    `fanout`). A declaration the messaging contract refuses is refused here."""
    found: dict[str, Requirement] = {}
    for name, declared in channels.items():
        subscriptions = list(declared["subscriptions"])
        try:
            (found[name],) = parse_requirements([
                {
                    "interface": INTERFACE,
                    "resource": declared["resource"],
                    "mode": declared["mode"],
                    "subscriptions": subscriptions,
                    "profiles": [declared["profile"]],
                    "operations": ["publish"],
                    "features": (
                        ["fanout"]
                        if declared["mode"] == "topic" and len(subscriptions) > 1
                        else []
                    ),
                }
            ])
        except MessagingError:
            raise ValueError(
                f"channel {name} is not a valid messaging requirement"
            ) from None
    return found


def message_ids(
    operation: str, actor: str, key: str, issued_at: str, ordinal: int
) -> tuple[str, str]:
    """`(message_id, causation_id)`: stable across retries with the same key and `issued_at`,
    distinct across actions and effects, and across a key reused after its receipt expired
    (a repeat of an id would be taken for a staged message that was never published)."""

    def digest(domain: str, *parts: object) -> str:
        text = json.dumps([domain, operation, actor, key, issued_at, *parts])
        return hashlib.sha256(text.encode()).hexdigest()

    return digest("batten.emit.message/1", ordinal), digest("batten.emit.causation/1")


def install(
    connection: psycopg.Connection[Any], channels: Mapping[str, Mapping[str, Any]]
) -> None:
    """Create the local outbox beside `app_data` and pair it with the guard schema."""
    connection.execute(f"CREATE SCHEMA {SCHEMA}")
    for migration in COMPONENT.migrations:
        for statement in migration.statements:
            connection.execute(
                cast(LiteralString, statement.replace("{schema}", SCHEMA))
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
    link(connection, TARGET)
    _runtime(connection)


def _runtime(connection: psycopg.Connection[Any]) -> None:
    """The role the outbox's own store (`PostgresMessageStore`) reads and settles through,
    so a consumer needs no access to `app_data` or the guard schema. The installer may
    `SET ROLE` to it; give another login membership to run a consumer under it."""
    role, schema = sql.Identifier(RUNTIME), sql.Identifier(SCHEMA)
    if (
        connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (RUNTIME,)
        ).fetchone()
        is None
    ):
        connection.execute(
            sql.SQL(
                "CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
                " NOREPLICATION"
            ).format(role)
        )
    connection.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, role))
    for migration in COMPONENT.migrations:
        for grant in migration.grants:
            connection.execute(
                sql.SQL("GRANT {} ON TABLE {}.{} TO {}").format(
                    sql.SQL(", ").join(
                        sql.SQL(cast(LiteralString, p)) for p in grant.privileges
                    ),
                    schema,
                    sql.Identifier(grant.table),
                    role,
                )
            )
    connection.execute(
        sql.SQL("GRANT {} TO current_user WITH INHERIT FALSE, SET TRUE").format(role)
    )


@contextmanager
def as_owner(
    connection: psycopg.Connection[Any], schema: str
) -> Generator[None, None, None]:
    """Act as the owner of `schema`, where that is another role the administrator can
    `SET ROLE` to. An error ends the transaction, and the role with it."""
    owner = connection.execute(
        "SELECT pg_get_userbyid(nspowner), current_user FROM pg_namespace WHERE nspname = %s",
        (schema,),
    ).fetchone()
    switch = owner is not None and owner[0] != owner[1]
    if switch:
        connection.execute(
            sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(owner[0]))
        )
    yield
    if switch:
        connection.execute("RESET ROLE")


def link(connection: psycopg.Connection[Any], target: StageTarget) -> None:
    """Pair the guard schema with the outbox in `target.schema`, in the caller's transaction.

    One random nonce is written to both sides (an existing outbox nonce is kept), and the
    guard runner receives the minimum access staging needs. Run it as the administrator after
    the messaging tables exist. Only the schema's owner may read and grant there; on a managed
    database that is a role the administrator can `SET ROLE` to (the stores migration gave it
    that), not the administrator itself."""
    with as_owner(connection, target.schema):
        nonce = _share(connection, target)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS batten_guard.messaging_installation"
        " (id boolean PRIMARY KEY DEFAULT TRUE CHECK (id), messaging_nonce text NOT NULL)"
    )
    connection.execute(
        "INSERT INTO batten_guard.messaging_installation (messaging_nonce) VALUES (%s)"
        " ON CONFLICT (id) DO UPDATE SET messaging_nonce = EXCLUDED.messaging_nonce",
        (nonce,),
    )
    connection.execute(
        "GRANT SELECT ON batten_guard.messaging_installation TO batten_guard_runner"
    )


def _share(connection: psycopg.Connection[Any], target: StageTarget) -> str:
    """The outbox's nonce, made when it has none, and the runner's rights on the outbox."""
    row = connection.execute(
        target.q("SELECT messaging_nonce FROM {s}.messaging_installation")
    ).fetchone()
    nonce = row[0] if row else secrets.token_hex(16)
    if row is None:
        connection.execute(
            target.q(
                "INSERT INTO {s}.messaging_installation (messaging_nonce) VALUES (%s)"
            ),
            (nonce,),
        )
    connection.execute(target.q("GRANT USAGE ON SCHEMA {s} TO batten_guard_runner"))
    for table, privileges in _GRANTS:
        connection.execute(
            sql.SQL(
                "GRANT {privileges} ON {schema}.{table} TO batten_guard_runner"
            ).format(
                privileges=sql.SQL(privileges),
                schema=sql.Identifier(target.schema),
                table=sql.Identifier(table),
            )
        )
    return nonce


def unlink(connection: psycopg.Connection[Any], target: StageTarget) -> None:
    """The other half of `link`, in the caller's transaction: the runner loses its rights on
    the outbox and the guard schema its half of the pairing. Staged messages stay."""
    with as_owner(connection, target.schema):
        for table, _ in _GRANTS:
            connection.execute(
                sql.SQL("REVOKE ALL ON {}.{} FROM batten_guard_runner").format(
                    sql.Identifier(target.schema), sql.Identifier(table)
                )
            )
        connection.execute(
            target.q("REVOKE USAGE ON SCHEMA {s} FROM batten_guard_runner")
        )
    connection.execute("DROP TABLE batten_guard.messaging_installation")


def verify(connection: psycopg.Connection[Any], target: StageTarget = TARGET) -> None:
    """Raise `ValueError` unless the guard schema and the outbox show the same nonce."""
    try:
        guard = connection.execute(
            "SELECT messaging_nonce FROM batten_guard.messaging_installation"
        ).fetchone()
        store = connection.execute(
            target.q("SELECT messaging_nonce FROM {s}.messaging_installation")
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
    issued_at: str,
    limits: StageLimits = StageLimits(),
    message_limits: Limits = Limits(),
    target: StageTarget = TARGET,
) -> list[dict[str, str]]:
    """Stage every message on `connection`; the receipt records `{channel, message_id}`."""
    if not messages:
        return []
    needs = requirements(channels)
    issuer = StageIssuer(target)
    started = time.monotonic()
    transaction = issuer.open(
        connection, actor=actor, deadline=started + ACTION_SECONDS
    )
    lock_resources_sync(
        target, transaction, [needs[m["channel"]] for m in messages], started
    )
    staged: list[dict[str, str]] = []
    for ordinal, message in enumerate(messages):
        requirement = needs[message["channel"]]
        message_id, causation_id = message_ids(
            operation, actor, key, issued_at, ordinal
        )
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
                target,
                transaction,
                requirement,
                outgoing,
                message_limits,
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
    "link",
    "message_ids",
    "stage_all",
    "unlink",
    "verify",
]
