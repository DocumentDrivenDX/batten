"""The audit record on PostgreSQL: one row for each thing a host says about a call, which no
role but the schema's owner can change or remove.

Version 1 is additive, so a process that does not know this component keeps running."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, LiteralString, cast

from batten.postgres import (
    Component,
    ConnectionSource,
    Migration,
    StoreUnavailable,
)
from psycopg import AsyncCursor, sql

CREATE = (
    "CREATE TABLE {schema}.audit_events ("
    ' application text COLLATE "C" NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,'
    " at timestamptz NOT NULL DEFAULT clock_timestamp(), actor text NOT NULL,"
    ' operation text NOT NULL, invocation text COLLATE "C" NOT NULL, status text NOT NULL,'
    " mutation boolean NOT NULL, frame jsonb NOT NULL, PRIMARY KEY (application, seq))"
)
BY_CALL = (
    "CREATE INDEX audit_events_call ON {schema}.audit_events (application, invocation)"
)
BY_TIME = "CREATE INDEX audit_events_time ON {schema}.audit_events (application, at)"
COMPONENT = Component(
    "audit",
    (
        Migration(
            1,
            (CREATE, BY_CALL, BY_TIME),
            (),
            additive=True,
            append_only=("audit_events",),
        ),
    ),
)
INSERT = (
    "INSERT INTO {schema}.audit_events"
    " (application, actor, operation, invocation, status, mutation, frame)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)"
)

__all__ = ["COMPONENT", "INSERT", "PostgresAudit", "audit_row"]


def audit_row(application: str, frame: Mapping[str, object]) -> tuple[object, ...]:
    """The values of `INSERT` for one audit frame."""
    return (
        application,
        frame["actor"],
        frame["operation"],
        frame["invocation"],
        frame["status"],
        frame["mutation"],
        json.dumps(frame, separators=(",", ":")),
    )


MAY_APPEND = "SELECT has_table_privilege({table}, 'INSERT')"


class PostgresAudit:
    """Appends a host's audit frames for one application (the family's scope). `append`
    returns only after the row is committed, and raises `StoreUnavailable` otherwise."""

    def __init__(self, source: ConnectionSource, application: str) -> None:
        self._source, self._application = source, application
        self._insert = sql.SQL(cast("LiteralString", INSERT)).format(
            schema=sql.Identifier(source.settings.schema)
        )
        self._probe = sql.SQL(MAY_APPEND).format(
            table=sql.Literal(f"{source.settings.schema}.audit_events")
        )

    async def append(self, frame: Mapping[str, object]) -> None:
        row = audit_row(self._application, frame)

        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(self._insert, row)

        await self._source.run(work)

    async def ready(self) -> bool:
        """Whether the table answers and this host may still add to it. Adds nothing."""

        async def work(cur: AsyncCursor[Any]) -> bool:
            await cur.execute(self._probe)
            row = await cur.fetchone()
            return row is not None and row[0] is True

        try:
            return await self._source.run(work)
        except StoreUnavailable:
            return False
