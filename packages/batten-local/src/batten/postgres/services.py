"""Service binding revisions on PostgreSQL: immutable in the database, one active revision per
requirement revision, and an append-only log of who activated or retired what."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar, LiteralString, cast

from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
)
from batten.services import ServiceBinding, ServicesError, check_binding
from psycopg import AsyncCursor, sql

CREATE_BINDINGS = (
    "CREATE TABLE {schema}.service_bindings ("
    ' scope text COLLATE "C" NOT NULL, id text COLLATE "C" NOT NULL,'
    ' binding_id text NOT NULL, requirement_revision text COLLATE "C" NOT NULL,'
    " export_revision text NOT NULL, deployment_revision text NOT NULL,"
    " resource_binding text NOT NULL, evidence_artifact_id text NOT NULL,"
    " evidence_sha256 text NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),"
    " issued bigint GENERATED ALWAYS AS IDENTITY,"
    " PRIMARY KEY (scope, id), UNIQUE (scope, id, requirement_revision))"
)
CREATE_ISSUED_INDEX = (
    "CREATE INDEX service_bindings_requirement ON {schema}.service_bindings"
    " (scope, requirement_revision, issued)"
)
CREATE_ACTIVE = (
    "CREATE TABLE {schema}.service_active ("
    ' scope text COLLATE "C" NOT NULL, requirement text COLLATE "C" NOT NULL,'
    ' binding text COLLATE "C" NOT NULL, activated_by text NOT NULL,'
    " activated_at timestamptz NOT NULL, PRIMARY KEY (scope, requirement),"
    " FOREIGN KEY (scope, binding, requirement) REFERENCES"
    " {schema}.service_bindings (scope, id, requirement_revision))"
)
CREATE_ACTIVATIONS = (
    "CREATE TABLE {schema}.service_activations ("
    ' scope text COLLATE "C" NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,'
    " requirement text NOT NULL, binding text NOT NULL,"
    " action text NOT NULL CHECK (action IN ('activate', 'retire')),"
    " actor text NOT NULL, at timestamptz NOT NULL, PRIMARY KEY (scope, seq))"
)

COMPONENT = Component(
    "services",
    (
        Migration(
            1,
            (CREATE_BINDINGS, CREATE_ISSUED_INDEX, CREATE_ACTIVE, CREATE_ACTIVATIONS),
            (Grant("service_active", ("SELECT", "INSERT", "UPDATE", "DELETE")),),
            additive=False,
            append_only=("service_bindings", "service_activations"),
        ),
    ),
)

__all__ = ["COMPONENT", "PostgresBindingStore"]
COLUMNS = (
    "id, binding_id, requirement_revision, export_revision, deployment_revision,"
    " resource_binding, evidence_artifact_id, evidence_sha256"
)


def _q(template: str, schema: str) -> sql.Composed:
    return sql.SQL(cast("LiteralString", template)).format(
        schema=sql.Identifier(schema)
    )


class PostgresBindingStore:
    """`services.Store` over the family's connection source. Every call is one
    transaction, every write is idempotent by value, and a database failure (including an
    ambiguous commit) is `store_unavailable`: nothing is cached, nothing replayed."""

    durable: ClassVar[bool] = True

    def __init__(self, source: ConnectionSource, scope: str) -> None:
        self._source, self._scope = source, scope
        self._schema = source.settings.schema

    async def _run(self, work: Any) -> Any:
        try:
            return await self._source.run(work)
        except StoreUnavailable:
            raise ServicesError("store_unavailable") from None

    def _t(self, template: str) -> sql.Composed:
        return _q(template, self._schema)

    async def issue(self, binding: ServiceBinding) -> None:
        check_binding(binding)
        row = tuple(binding.__dict__.values())

        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(
                self._t(
                    f"INSERT INTO {{schema}}.service_bindings (scope, {COLUMNS})"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (scope, id) DO NOTHING RETURNING id"
                ),
                (self._scope, *row),
            )
            if await cur.fetchone() is not None:
                return
            await cur.execute(
                self._t(
                    f"SELECT {COLUMNS} FROM {{schema}}.service_bindings"
                    " WHERE scope = %s AND id = %s"
                ),
                (self._scope, binding.id),
            )
            found = await cur.fetchone()
            if found is None or tuple(found) != row:
                raise ServicesError("artifact_invalid", "conflicting revision")

        await self._run(work)

    async def activate(self, requirement: str, binding: str, by: str) -> None:
        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(
                self._t(
                    "INSERT INTO {schema}.service_active (scope, requirement, binding,"
                    " activated_by, activated_at) SELECT scope, requirement_revision, id,"
                    " %s, now() FROM {schema}.service_bindings"
                    " WHERE scope = %s AND id = %s AND requirement_revision = %s"
                    " ON CONFLICT (scope, requirement) DO UPDATE SET"
                    " binding = EXCLUDED.binding, activated_by = EXCLUDED.activated_by,"
                    " activated_at = EXCLUDED.activated_at RETURNING binding"
                ),
                (by, self._scope, binding, requirement),
            )
            if await cur.fetchone() is None:
                raise ServicesError("binding_stale", binding)
            await self._log(cur, requirement, binding, "activate", by)

        await self._run(work)

    async def retire(self, requirement: str, by: str) -> None:
        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(
                self._t(
                    "DELETE FROM {schema}.service_active"
                    " WHERE scope = %s AND requirement = %s RETURNING binding"
                ),
                (self._scope, requirement),
            )
            row = await cur.fetchone()
            if row is not None:
                await self._log(cur, requirement, row[0], "retire", by)

        await self._run(work)

    async def _log(
        self,
        cur: AsyncCursor[Any],
        requirement: str,
        binding: str,
        action: str,
        by: str,
    ) -> None:
        await cur.execute(
            self._t(
                "INSERT INTO {schema}.service_activations"
                " (scope, requirement, binding, action, actor, at)"
                " VALUES (%s, %s, %s, %s, %s, now())"
            ),
            (self._scope, requirement, binding, action, by),
        )

    async def active(self, requirement: str) -> ServiceBinding | None:
        async def work(cur: AsyncCursor[Any]) -> ServiceBinding | None:
            await cur.execute(
                self._t(
                    "SELECT b.id, b.binding_id, b.requirement_revision,"
                    " b.export_revision, b.deployment_revision, b.resource_binding,"
                    " b.evidence_artifact_id, b.evidence_sha256"
                    " FROM {schema}.service_active a JOIN {schema}.service_bindings b"
                    " ON b.scope = a.scope AND b.id = a.binding"
                    " WHERE a.scope = %s AND a.requirement = %s"
                ),
                (self._scope, requirement),
            )
            row = await cur.fetchone()
            return None if row is None else ServiceBinding(*row)

        found: ServiceBinding | None = await self._run(work)
        return found

    async def history(self, requirement: str) -> Sequence[ServiceBinding]:
        async def work(cur: AsyncCursor[Any]) -> list[ServiceBinding]:
            await cur.execute(
                self._t(
                    f"SELECT {COLUMNS} FROM {{schema}}.service_bindings"
                    " WHERE scope = %s AND requirement_revision = %s ORDER BY issued"
                ),
                (self._scope, requirement),
            )
            return [ServiceBinding(*r) for r in await cur.fetchall()]

        found: list[ServiceBinding] = await self._run(work)
        return found
