"""Invitations and the people they admitted, on PostgreSQL, shared by every instance of one
application. The tables are version 2 of the `identity` component (`batten.postgres.identity`).

A join is decided by `batten.invitations.decide` inside one transaction that holds the
application's join lock, so two joins never both take the last use and one user id never gets two
permanent ids. That transaction is always READ COMMITTED, whatever the database's default: each
statement after the lock then sees every join committed before it. Under a snapshot taken before
the lock, as repeatable read takes it, the lock would protect nothing. The join's record is
written before COMMIT, so a record that fails rolls the admission back; such a join is not
retried, so the record is not written twice. A record kept on this source is written on the
join's own transaction (`ConnectionSource.sharing`), so a join holding the lock never waits
for a second connection from the pool. A record that swallows a database error leaves the
transaction failed, which COMMIT would end as a rollback without an error: such a join is
refused with `StoreUnavailable`, so the store never returns a join it did not keep. The runtime role can insert rows and set a revocation or a removal once; it cannot
delete a row or change anything else."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any, LiteralString

from batten.invitations import (
    Admission,
    Invitation,
    InvitationError,
    Join,
    Joined,
    Person,
    Scope,
    decide,
    parse_token,
)
from batten.postgres import ConnectionSource, StoreUnavailable
from psycopg import AsyncCursor, errors, pq, sql

__all__ = ["PostgresInvitations"]

INVITATION_COLUMNS: LiteralString = (
    "id, secret_hash, inviter_subject, inviter_user_id, inviter_email, role,"
    " scope_kind, scope_id, fields, email, use_limit, created_at, expires_at, revoked_at"
)
ADMISSION_COLUMNS: LiteralString = (
    "invitation_id, person_id, subject, user_id, role, scope_kind, scope_id, fields,"
    " joined_at, removed_at"
)
ADD: LiteralString = (
    "INSERT INTO {} (application, " + INVITATION_COLUMNS + ")"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
GET: LiteralString = (
    "SELECT " + INVITATION_COLUMNS + " FROM {} WHERE application = %s AND id = %s"
)
LISTED: LiteralString = (
    "SELECT " + INVITATION_COLUMNS + " FROM {}"
    " WHERE application = %s AND scope_kind = %s AND scope_id = %s"
    " ORDER BY created_at, id"
)
INERROR = pq.TransactionStatus.INERROR
READ_COMMITTED: LiteralString = "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"
LOCK: LiteralString = "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))"
KNOWN: LiteralString = (
    "SELECT " + ADMISSION_COLUMNS + " FROM {}"
    " WHERE application = %s AND (subject = %s OR user_id = %s)"
    " ORDER BY joined_at, invitation_id"
)
USES: LiteralString = (
    "SELECT count(*) FROM {} WHERE application = %s AND invitation_id = %s"
)
ADMIT: LiteralString = (
    "INSERT INTO {} (application, " + ADMISSION_COLUMNS + ")"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
REVOKE: LiteralString = (
    "UPDATE {} SET revoked_at = %s"
    " WHERE application = %s AND id = %s AND revoked_at IS NULL"
)
BY_USER: LiteralString = (
    "SELECT " + ADMISSION_COLUMNS + " FROM {}"
    " WHERE application = %s AND user_id = %s ORDER BY joined_at, invitation_id"
)
REMOVE: LiteralString = (
    "UPDATE {} SET removed_at = %s WHERE application = %s AND person_id = %s"
    " AND scope_kind = %s AND scope_id = %s AND removed_at IS NULL"
)


def _invitation(row: Sequence[Any]) -> Invitation:
    return Invitation(
        id=row[0],
        secret_hash=row[1],
        inviter=Person(row[2], row[3], row[4]),
        role=row[5],
        scope=Scope(row[6], row[7]),
        fields=tuple(row[8]),
        email=row[9],
        limit=row[10],
        created_at=row[11],
        expires_at=row[12],
        revoked_at=row[13],
    )


def _admission(row: Sequence[Any]) -> Admission:
    return Admission(
        invitation_id=row[0],
        person_id=row[1],
        subject=row[2],
        user_id=row[3],
        role=row[4],
        scope=Scope(row[5], row[6]),
        fields=dict(row[7]),
        joined_at=row[8],
        removed_at=row[9],
    )


class PostgresInvitations:
    """A `batten.invitations.Store` for one application. A database failure raises
    `StoreUnavailable`; a refusal raises `InvitationError`."""

    def __init__(self, source: ConnectionSource, application: str) -> None:
        self._source, self._application = source, application
        schema = source.settings.schema
        self._invitations = sql.Identifier(schema, "invitations")
        self._admissions = sql.Identifier(schema, "invitation_admissions")

    def _sql(self, text: LiteralString, table: sql.Identifier) -> sql.Composed:
        return sql.SQL(text).format(table)

    async def add(self, invitation: Invitation) -> None:
        i = invitation

        async def work(cur: AsyncCursor[Any]) -> None:
            try:
                await cur.execute(
                    self._sql(ADD, self._invitations),
                    (
                        self._application,
                        i.id,
                        i.secret_hash,
                        i.inviter.subject,
                        i.inviter.user_id,
                        i.inviter.email,
                        i.role,
                        i.scope.kind,
                        i.scope.id,
                        list(i.fields),
                        i.email,
                        i.limit,
                        i.created_at,
                        i.expires_at,
                        i.revoked_at,
                    ),
                )
            except errors.UniqueViolation:
                raise InvitationError("duplicate") from None

        await self._source.run(work, retry=False)

    async def _get(self, cur: AsyncCursor[Any], id: str) -> Invitation | None:
        await cur.execute(self._sql(GET, self._invitations), (self._application, id))
        row = await cur.fetchone()
        return None if row is None else _invitation(row)

    async def get(self, id: str) -> Invitation | None:
        async def work(cur: AsyncCursor[Any]) -> Invitation | None:
            return await self._get(cur, id)

        return await self._source.run(work)

    async def listed(self, scope: Scope) -> tuple[Invitation, ...]:
        async def work(cur: AsyncCursor[Any]) -> tuple[Invitation, ...]:
            await cur.execute(
                self._sql(LISTED, self._invitations),
                (self._application, scope.kind, scope.id),
            )
            return tuple(_invitation(r) for r in await cur.fetchall())

        return await self._source.run(work)

    async def join(self, join: Join) -> Joined:
        id, secret = parse_token(join.token)
        person = join.person

        async def work(cur: AsyncCursor[Any]) -> Joined:
            await cur.execute(READ_COMMITTED)
            await cur.execute(LOCK, (f"batten.invitations:{self._application}",))
            invitation = await self._get(cur, id)
            await cur.execute(
                self._sql(KNOWN, self._admissions),
                (self._application, person.subject, person.user_id),
            )
            known = tuple(_admission(r) for r in await cur.fetchall())
            await cur.execute(
                self._sql(USES, self._admissions), (self._application, id)
            )
            counted = await cur.fetchone()
            joined = decide(
                join, invitation, secret, known, counted[0] if counted else 0
            )
            if joined.new:
                a = joined.admission
                await cur.execute(
                    self._sql(ADMIT, self._admissions),
                    (
                        self._application,
                        a.invitation_id,
                        a.person_id,
                        a.subject,
                        a.user_id,
                        a.role,
                        a.scope.kind,
                        a.scope.id,
                        json.dumps(dict(a.fields), sort_keys=True),
                        a.joined_at,
                        a.removed_at,
                    ),
                )
            if join.recorded is not None:
                with self._source.sharing(cur):
                    await join.recorded(joined)
                if cur.connection.info.transaction_status == INERROR:
                    raise StoreUnavailable
            return joined

        return await self._source.run(work, retry=join.recorded is None)

    async def revoke(self, id: str, at: datetime) -> Invitation:
        async def work(cur: AsyncCursor[Any]) -> Invitation:
            await cur.execute(
                self._sql(REVOKE, self._invitations), (at, self._application, id)
            )
            invitation = await self._get(cur, id)
            if invitation is None:
                raise InvitationError("invitation_unknown")
            return invitation

        return await self._source.run(work)

    async def admissions(self, user_id: str) -> tuple[Admission, ...]:
        async def work(cur: AsyncCursor[Any]) -> tuple[Admission, ...]:
            await cur.execute(
                self._sql(BY_USER, self._admissions), (self._application, user_id)
            )
            return tuple(_admission(r) for r in await cur.fetchall())

        return await self._source.run(work)

    async def remove(self, person_id: str, scope: Scope, at: datetime) -> int:
        async def work(cur: AsyncCursor[Any]) -> int:
            await cur.execute(
                self._sql(REMOVE, self._admissions),
                (at, self._application, person_id, scope.kind, scope.id),
            )
            return cur.rowcount

        return await self._source.run(work)
