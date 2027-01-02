from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, LiteralString, TypeVar

import psycopg
from batten.hosting.signin import (
    EndReason,
    Outcome,
    RenewalClaim,
    RenewalKeys,
    RenewalRecord,
    RenewalStatus,
    SealedCredential,
    Session,
    StoredSession,
    claim_record,
    complete_record,
    handle_hash,
)
from batten.postgres import ConnectionSource, StoreUnavailable
from psycopg import AsyncConnection, AsyncCursor, sql

T = TypeVar("T")
_META: LiteralString = (
    "s.issuer, s.subject, s.email, s.email_verified, s.groups, s.created_at,"
    " s.last_seen, s.idle_expires_at, s.absolute_expires_at, i.allowed_roles,"
    " ARRAY(SELECT role FROM {groups} g WHERE g.application=s.application AND g.issuer=s.issuer"
    " AND g.group_id=ANY(s.groups) AND g.role=ANY(i.allowed_roles)"
    " UNION SELECT role FROM {roster} r WHERE r.application=s.application AND r.issuer=s.issuer"
    " AND r.subject=s.subject AND r.role=ANY(i.allowed_roles) ORDER BY role),"
    " s.ended_at, s.ended_reason, i.removed_at"
)
_FROM: LiteralString = (
    " FROM {sessions} s JOIN {issuers} i USING (application, issuer)"
    " WHERE s.application=%s AND s.session_hash=%s FOR UPDATE OF s"
)
_CLEAR: LiteralString = (
    " ended_at=%s, ended_reason=%s, encrypted_renewal_key=NULL, renewal_key_version=NULL,"
    " initial_nonce_hash=NULL, renewal_state='ended', claim_owner=NULL, claim_until=NULL"
)


class _PostgresRenewalStore:
    def __init__(
        self,
        source: ConnectionSource,
        application: str,
        keys: RenewalKeys | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        lease: timedelta = timedelta(seconds=30),
        admin_conninfo: str | None = None,
    ) -> None:
        if lease <= timedelta(0):
            raise ValueError("invalid renewal lease")
        self._source, self._application, self._keys = source, application, keys
        self._clock, self._lease, self._admin_conninfo = clock, lease, admin_conninfo
        schema = source.settings.schema
        self._tables = {
            name: sql.Identifier(schema, "sign_in_" + table)
            for name, table in (
                ("sessions", "sessions"),
                ("issuers", "issuers"),
                ("attempts", "attempts"),
                ("groups", "group_roles"),
                ("roster", "roster"),
            )
        }

    async def _execute(
        self, cur: AsyncCursor[Any], statement: LiteralString, *params: Any
    ) -> None:
        await cur.execute(sql.SQL(statement).format(**self._tables), params)

    async def _locked(self, cur: AsyncCursor[Any]) -> datetime:
        await cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (self._source.settings.schema + ":signin:" + self._application,),
        )
        await cur.execute(
            "SELECT COALESCE(%s::timestamptz, clock_timestamp())",
            (self._clock() if self._clock else None,),
        )
        row = await cur.fetchone()
        if row is None:
            raise StoreUnavailable
        return row[0]

    async def _run(
        self,
        work: Callable[[AsyncCursor[Any], datetime], Awaitable[T]],
        *,
        admin: bool = False,
    ) -> T:
        async def locked(cur: AsyncCursor[Any]) -> T:
            return await work(cur, await self._locked(cur))

        if not admin:
            return await self._source.run_committed(locked)
        if self._admin_conninfo is None:
            raise ValueError("sign-in administration requires an owner connection")
        try:
            async with await AsyncConnection.connect(self._admin_conninfo) as conn:
                await conn.execute(
                    sql.SQL("SET LOCAL ROLE {}").format(
                        sql.Identifier(self._source.settings.schema + "_owner")
                    )
                )
                await conn.execute("SET LOCAL search_path = pg_catalog")
                async with conn.cursor() as cur:
                    return await locked(cur)
        except psycopg.Error:
            raise StoreUnavailable from None

    async def _active(self, cur: AsyncCursor[Any], issuer: str) -> bool:
        await self._execute(
            cur,
            "SELECT 1 FROM {issuers} WHERE application=%s AND issuer=%s AND removed_at IS NULL",
            self._application,
            issuer,
        )
        return await cur.fetchone() is not None

    async def _clear(
        self, cur: AsyncCursor[Any], hashed: str, now: datetime, reason: EndReason
    ) -> None:
        await self._execute(
            cur,
            "UPDATE {sessions} SET"
            + _CLEAR
            + " WHERE application=%s AND session_hash=%s AND ended_at IS NULL",
            now,
            reason,
            self._application,
            hashed,
        )

    @staticmethod
    def _session(row: tuple[Any, ...]) -> Session:
        return Session(
            row[0],
            row[1],
            row[2],
            row[3],
            tuple(row[4]),
            row[5],
            row[6],
            row[7],
            row[8],
            tuple(row[9]),
            tuple(row[10]),
        )

    async def _reason(
        self,
        cur: AsyncCursor[Any],
        hashed: str,
        row: tuple[Any, ...] | None,
        now: datetime,
    ) -> str | None:
        if row is None:
            return "no_session"
        if row[13] is not None:
            await self._clear(cur, hashed, now, "issuer_removed")
            return "issuer_removed"
        if row[11] is not None:
            return "session_ended"
        if min(row[7], row[8]) <= now:
            await self._clear(cur, hashed, now, "expired")
            return "session_expired"
        return None

    async def _load(
        self, cur: AsyncCursor[Any], hashed: str, now: datetime
    ) -> StoredSession | str:
        await self._execute(
            cur,
            "SELECT "
            + _META
            + ", s.encrypted_renewal_key, s.renewal_key_version, s.initial_nonce_hash,"
            " s.generation, s.renewal_state, s.claim_owner, s.claim_until" + _FROM,
            self._application,
            hashed,
        )
        row = await cur.fetchone()
        reason = await self._reason(cur, hashed, row, now)
        if reason is not None or row is None:
            return reason or "no_session"
        session = self._session(row)
        sealed = SealedCredential(row[15], row[14]) if row[14] is not None else None
        record = RenewalRecord(sealed, *row[16:21])
        return StoredSession(
            session, session.idle_expires_at - session.last_seen, record
        )

    async def _save(
        self,
        cur: AsyncCursor[Any],
        hashed: str,
        previous: StoredSession,
        row: StoredSession,
        now: datetime,
    ) -> None:
        record = row.renewal
        sealed = record.sealed
        await self._execute(
            cur,
            "UPDATE {sessions} SET encrypted_renewal_key=%s,renewal_key_version=%s,initial_nonce_hash=%s,"
            " generation=%s,renewal_state=%s,claim_owner=%s,claim_until=%s,ended_at=%s,ended_reason=%s"
            " WHERE application=%s AND session_hash=%s AND ended_at IS NULL"
            " AND generation=%s AND renewal_state=%s AND claim_owner IS NOT DISTINCT FROM %s"
            " AND idle_expires_at>%s AND absolute_expires_at>%s"
            " AND EXISTS (SELECT 1 FROM {issuers} i WHERE i.application=%s AND i.issuer=%s AND i.removed_at IS NULL)",
            sealed.ciphertext if sealed else None,
            sealed.version if sealed else None,
            record.initial_nonce_hash,
            record.generation,
            record.state,
            record.owner,
            record.lease_until,
            row.ended_at,
            row.ended_reason,
            self._application,
            hashed,
            previous.renewal.generation,
            previous.renewal.state,
            previous.renewal.owner,
            now,
            now,
            self._application,
            row.session.issuer,
        )
        if cur.rowcount != 1:
            raise StoreUnavailable

    async def renewal_status(self, handle: str) -> RenewalStatus:
        hashed = handle_hash(handle)
        if hashed is None:
            return RenewalStatus(0, "malformed")

        async def work(cur: AsyncCursor[Any], now: datetime) -> RenewalStatus:
            row = await self._load(cur, hashed, now)
            if isinstance(row, str):
                return RenewalStatus(0, row)
            record = row.renewal.expire_claim(now)
            if record != row.renewal:
                await self._save(cur, hashed, row, replace(row, renewal=record), now)
            return record.status()

        return await self._run(work)

    async def claim(self, handle: str, generation: int) -> RenewalClaim | RenewalStatus:
        hashed = handle_hash(handle)
        if hashed is None:
            return RenewalStatus(0, "malformed")

        async def work(
            cur: AsyncCursor[Any], now: datetime
        ) -> RenewalClaim | RenewalStatus:
            row = await self._load(cur, hashed, now)
            if isinstance(row, str):
                return RenewalStatus(0, row)
            updated, result = claim_record(
                self._application, hashed, row, generation, now, self._lease, self._keys
            )
            if updated != row:
                await self._save(cur, hashed, row, updated, now)
            return result

        return await self._run(work)

    async def complete(
        self,
        handle: str,
        claim: RenewalClaim,
        outcome: Outcome,
        replacement: str | None = None,
    ) -> bool:
        hashed = handle_hash(handle)
        if hashed is None:
            return False

        async def work(cur: AsyncCursor[Any], now: datetime) -> bool:
            row = await self._load(cur, hashed, now)
            if isinstance(row, str):
                return False
            updated, result = complete_record(
                self._application,
                hashed,
                row,
                claim,
                outcome,
                replacement,
                now,
                self._keys,
            )
            if updated != row:
                await self._save(cur, hashed, row, updated, now)
            return result

        return await self._run(work)
