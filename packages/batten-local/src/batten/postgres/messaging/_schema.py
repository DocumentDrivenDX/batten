"""Tables, indexes and the component declaration of the messaging store."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from batten.messaging import Requirement
from batten.postgres import Component, Grant, Migration

MAX_BODY = 1_048_576
OPEN = "state IN ('ready', 'leased')"

CREATE_RESOURCES = (
    "CREATE TABLE {schema}.messaging_resources ("
    ' scope text COLLATE "C" NOT NULL, resource text COLLATE "C" NOT NULL,'
    " topology text NOT NULL, PRIMARY KEY (scope, resource))"
)
CREATE_SUBSCRIPTIONS = (
    "CREATE TABLE {schema}.messaging_subscriptions ("
    ' scope text COLLATE "C" NOT NULL, resource text COLLATE "C" NOT NULL,'
    ' subscription text COLLATE "C" NOT NULL,'
    " PRIMARY KEY (scope, resource, subscription),"
    " FOREIGN KEY (scope, resource) REFERENCES {schema}.messaging_resources)"
)
CREATE_MESSAGES = (
    "CREATE TABLE {schema}.messaging_messages ("
    ' scope text COLLATE "C" NOT NULL, resource text COLLATE "C" NOT NULL,'
    ' message_id text COLLATE "C" NOT NULL, profile text NOT NULL,'
    f" body bytea NOT NULL CHECK (octet_length(body) <= {MAX_BODY}),"
    " headers text NOT NULL, correlation text, causation text, digest text NOT NULL,"
    " accepted_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,"
    " publisher text NOT NULL, PRIMARY KEY (scope, resource, message_id))"
)
CREATE_DELIVERIES = (
    "CREATE TABLE {schema}.messaging_deliveries ("
    " seq bigint GENERATED ALWAYS AS IDENTITY,"
    ' delivery_id text COLLATE "C" PRIMARY KEY,'
    ' scope text COLLATE "C" NOT NULL, resource text COLLATE "C" NOT NULL,'
    ' message_id text COLLATE "C" NOT NULL, subscription text COLLATE "C" NOT NULL,'
    " state text NOT NULL CHECK (state IN"
    " ('ready', 'leased', 'acked', 'rejected', 'exhausted', 'expired')),"
    " attempt int NOT NULL DEFAULT 0, visible_at timestamptz, claim_started timestamptz,"
    ' generation text COLLATE "C", settlement text, settled_at timestamptz,'
    " payload_bytes int NOT NULL, expires_at timestamptz NOT NULL,"
    " FOREIGN KEY (scope, resource, message_id)"
    "  REFERENCES {schema}.messaging_messages ON DELETE CASCADE,"
    " FOREIGN KEY (scope, resource, subscription)"
    "  REFERENCES {schema}.messaging_subscriptions)"
    " WITH (fillfactor = 70, autovacuum_vacuum_scale_factor = 0.02)"
)
INDEXES = (
    "CREATE INDEX messaging_deliveries_open ON {schema}.messaging_deliveries"
    " (scope, resource, subscription, visible_at, seq)"
    " WHERE state IN ('ready', 'leased')",
    "CREATE UNIQUE INDEX messaging_deliveries_generation"
    " ON {schema}.messaging_deliveries (generation) WHERE generation IS NOT NULL",
    "CREATE INDEX messaging_deliveries_message ON {schema}.messaging_deliveries"
    " (scope, resource, message_id)",
    "CREATE INDEX messaging_messages_expiry ON {schema}.messaging_messages"
    " (scope, expires_at)",
)

COMPONENT = Component(
    "messaging",
    (
        Migration(
            1,
            (
                CREATE_RESOURCES,
                CREATE_SUBSCRIPTIONS,
                CREATE_MESSAGES,
                CREATE_DELIVERIES,
                *INDEXES,
            ),
            (
                # FOR UPDATE needs UPDATE, so the two lock rows carry it.
                Grant("messaging_resources", ("SELECT", "INSERT", "UPDATE")),
                Grant("messaging_subscriptions", ("SELECT", "INSERT", "UPDATE")),
                Grant("messaging_messages", ("SELECT", "INSERT", "DELETE")),
                Grant("messaging_deliveries", ("SELECT", "INSERT", "UPDATE")),
            ),
            additive=False,
        ),
        Migration(
            2,
            (
                "ALTER TABLE {schema}.messaging_resources"
                " ADD COLUMN publish_seq bigint NOT NULL DEFAULT 0",
                "CREATE TABLE {schema}.messaging_installation ("
                " id boolean PRIMARY KEY DEFAULT TRUE CHECK (id),"
                " messaging_nonce text NOT NULL)",
            ),
            (Grant("messaging_installation", ("SELECT",)),),
            additive=True,
        ),
    ),
)


@dataclass(frozen=True)
class MaintenanceReport:
    expired: int
    exhausted: int
    purged: int


def topology_digest(requirement: Requirement) -> str:
    body = [requirement.mode, sorted(requirement.subscriptions)]
    return hashlib.sha256(json.dumps(body).encode()).hexdigest()
