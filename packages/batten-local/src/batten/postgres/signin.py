from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from batten.hosting.signin import (
    Attempt,
    EndReason,
    NewSession,
    Revocation,
    Session,
    handle_hash,
    new_record,
    revocation,
)
from batten.postgres import StoreUnavailable
from psycopg import AsyncCursor

from ._signin_renewal import _CLEAR, _FROM, _META, _PostgresRenewalStore
from ._signin_schema import MIGRATION

__all__ = ["MIGRATION", "PostgresSignInStore"]


class PostgresSignInStore(_PostgresRenewalStore):
    async def register_issuer(
        self, issuer: str, client_id: str, roles: tuple[str, ...]
    ) -> None:
        async def work(cur: AsyncCursor[Any], now: datetime) -> None:
            await self._execute(
                cur,
                "INSERT INTO {issuers} (application, issuer, client_id, first_sign_in_at, allowed_roles)"
                " VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                self._application,
                issuer,
                client_id,
                now,
                list(roles),
            )
            await self._execute(
                cur,
                "SELECT client_id, removed_at FROM {issuers} WHERE application=%s AND issuer=%s",
                self._application,
                issuer,
            )
            found = await cur.fetchone()
            if found is None or found[1] is not None:
                raise ValueError("issuer removed")
            if found[0] != client_id:
                raise ValueError(
                    f"issuer client id changed from {found[0]} to {client_id}"
                )

        await self._run(work)

    async def configure_roles(
        self,
        issuer: str,
        allowed: tuple[str, ...],
        groups: Mapping[str, tuple[str, ...]],
        roster: Mapping[str, tuple[str, ...]],
    ) -> None:
        async def work(cur: AsyncCursor[Any], now: datetime) -> None:
            await self._execute(
                cur,
                "UPDATE {issuers} SET allowed_roles=%s WHERE application=%s AND issuer=%s AND removed_at IS NULL",
                list(allowed),
                self._application,
                issuer,
            )
            if cur.rowcount != 1:
                raise ValueError("issuer unavailable")
            await self._execute(
                cur,
                "DELETE FROM {groups} WHERE application=%s AND issuer=%s",
                self._application,
                issuer,
            )
            await self._execute(
                cur,
                "DELETE FROM {roster} WHERE application=%s AND issuer=%s",
                self._application,
                issuer,
            )
            for group, roles in groups.items():
                for role in set(roles):
                    await self._execute(
                        cur,
                        "INSERT INTO {groups} VALUES (%s,%s,%s,%s)",
                        self._application,
                        issuer,
                        group,
                        role,
                    )
            for subject, roles in roster.items():
                for role in set(roles):
                    await self._execute(
                        cur,
                        "INSERT INTO {roster} VALUES (%s,%s,%s,%s)",
                        self._application,
                        issuer,
                        subject,
                        role,
                    )

        await self._run(work, admin=True)

    async def create_attempt(
        self, state: str, issuer: str, nonce: str, verifier: str, return_path: str
    ) -> bool:
        hashed = handle_hash(state)
        if hashed is None:
            return False

        async def work(cur: AsyncCursor[Any], now: datetime) -> bool:
            if not await self._active(cur, issuer):
                return False
            await self._execute(
                cur,
                "INSERT INTO {attempts} SELECT %s,%s,%s,%s,%s,%s,%s"
                " WHERE (SELECT count(*) FROM {attempts} WHERE application=%s AND expires_at>%s)<10000"
                " ON CONFLICT DO NOTHING",
                self._application,
                hashed,
                issuer,
                nonce,
                verifier,
                return_path,
                now + timedelta(minutes=10),
                self._application,
                now,
            )
            return cur.rowcount == 1

        return await self._run(work)

    async def consume_attempt(self, state: str, issuer: str) -> Attempt | None:
        hashed = handle_hash(state)
        if hashed is None:
            return None

        async def work(cur: AsyncCursor[Any], now: datetime) -> Attempt | None:
            if not await self._active(cur, issuer):
                return None
            await self._execute(
                cur,
                "DELETE FROM {attempts} WHERE application=%s AND state_hash=%s AND issuer=%s AND expires_at>%s"
                " RETURNING issuer, nonce, verifier, return_path, expires_at",
                self._application,
                hashed,
                issuer,
                now,
            )
            found = await cur.fetchone()
            return Attempt(*found) if found else None

        return await self._run(work)

    async def create_session(
        self, handle: str, value: NewSession, previous: str | None = None
    ) -> bool:
        hashed = handle_hash(handle)
        if hashed is None:
            return False

        async def work(cur: AsyncCursor[Any], now: datetime) -> bool:
            if not await self._active(cur, value.issuer):
                return False
            row = new_record(self._application, hashed, value, now, self._keys)
            sealed = row.renewal.sealed
            await self._execute(
                cur,
                "INSERT INTO {sessions} (application,session_hash,issuer,subject,email,email_verified,groups,"
                " created_at,last_seen,idle_expires_at,absolute_expires_at,encrypted_renewal_key,renewal_key_version,"
                " initial_nonce_hash,renewal_state) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ready')"
                " ON CONFLICT DO NOTHING",
                self._application,
                hashed,
                value.issuer,
                value.subject,
                value.email,
                value.email_verified,
                list(value.groups),
                now,
                now,
                row.session.idle_expires_at,
                row.session.absolute_expires_at,
                sealed.ciphertext if sealed else None,
                sealed.version if sealed else None,
                row.renewal.initial_nonce_hash,
            )
            if cur.rowcount != 1:
                return False
            old = handle_hash(previous) if previous else None
            if old is not None and old != hashed:
                await self._clear(cur, old, now, "replaced")
            await self._execute(
                cur,
                "UPDATE {sessions} SET"
                + _CLEAR
                + " WHERE application=%s AND issuer=%s AND subject=%s"
                " AND ended_at IS NULL AND (idle_expires_at<=%s OR absolute_expires_at<=%s)",
                now,
                "expired",
                self._application,
                value.issuer,
                value.subject,
                now,
                now,
            )
            await self._execute(
                cur,
                "UPDATE {sessions} SET"
                + _CLEAR
                + " WHERE application=%s AND session_hash IN"
                " (SELECT session_hash FROM {sessions} WHERE application=%s AND issuer=%s AND subject=%s"
                " AND ended_at IS NULL ORDER BY (session_hash=%s) DESC, created_at DESC, session_hash DESC OFFSET 20)",
                now,
                "evicted",
                self._application,
                self._application,
                value.issuer,
                value.subject,
                hashed,
            )
            return True

        return await self._run(work)

    async def identify(self, handle: str) -> Session | str:
        hashed = handle_hash(handle)
        if hashed is None:
            return "malformed"

        async def work(cur: AsyncCursor[Any], now: datetime) -> Session | str:
            await self._execute(
                cur, "SELECT " + _META + _FROM, self._application, hashed
            )
            row = await cur.fetchone()
            reason = await self._reason(cur, hashed, row, now)
            if reason is not None or row is None:
                return reason or "no_session"
            session = self._session(row)
            if session.last_seen + timedelta(minutes=1) <= now:
                await self._execute(
                    cur,
                    "UPDATE {sessions} SET last_seen=%s WHERE application=%s AND session_hash=%s RETURNING idle_expires_at",
                    now,
                    self._application,
                    hashed,
                )
                updated = await cur.fetchone()
                if updated is None:
                    raise StoreUnavailable
                session = replace(session, last_seen=now, idle_expires_at=updated[0])
            return session

        return await self._run(work)

    async def end_session(self, handle: str) -> Revocation | None:
        hashed = handle_hash(handle)
        if hashed is None:
            return None

        async def work(cur: AsyncCursor[Any], now: datetime) -> Revocation | None:
            row = await self._load(cur, hashed, now)
            if isinstance(row, str):
                return None
            await self._clear(cur, hashed, now, "sign_out")
            return revocation(self._application, hashed, row, self._keys)

        return await self._run(work)

    async def _end_matching(
        self,
        cur: AsyncCursor[Any],
        now: datetime,
        issuer: str,
        subject: str | None,
        reason: EndReason,
    ) -> tuple[Revocation, ...]:
        await self._execute(
            cur,
            "SELECT session_hash FROM {sessions} WHERE application=%s AND issuer=%s"
            " AND (%s::text IS NULL OR subject=%s) AND ended_at IS NULL",
            self._application,
            issuer,
            subject,
            subject,
        )
        found = await cur.fetchall()
        result = []
        for (hashed,) in found:
            row = await self._load(cur, hashed, now)
            if isinstance(row, str):
                continue
            await self._clear(cur, hashed, now, reason)
            credential = revocation(self._application, hashed, row, self._keys)
            if credential is not None:
                result.append(credential)
        return tuple(result)

    async def end_person(self, issuer: str, subject: str) -> tuple[Revocation, ...]:
        async def work(cur: AsyncCursor[Any], now: datetime) -> tuple[Revocation, ...]:
            return await self._end_matching(cur, now, issuer, subject, "person_end")

        return await self._run(work)

    async def remove_issuer(self, issuer: str) -> tuple[Revocation, ...]:
        async def work(cur: AsyncCursor[Any], now: datetime) -> tuple[Revocation, ...]:
            result = await self._end_matching(cur, now, issuer, None, "issuer_removed")
            await self._execute(
                cur,
                "UPDATE {issuers} SET removed_at=%s WHERE application=%s AND issuer=%s AND removed_at IS NULL",
                now,
                self._application,
                issuer,
            )
            await self._execute(
                cur,
                "DELETE FROM {attempts} WHERE application=%s AND issuer=%s",
                self._application,
                issuer,
            )
            return result

        return await self._run(work, admin=True)

    async def cleanup(self) -> None:
        async def work(cur: AsyncCursor[Any], now: datetime) -> None:
            await self._cleanup(cur, now)

        await self._run(work)

    async def _cleanup(self, cur: AsyncCursor[Any], now: datetime) -> None:
        await self._execute(
            cur,
            "UPDATE {sessions} SET"
            + _CLEAR
            + " WHERE application=%s AND ended_at IS NULL"
            " AND (idle_expires_at<=%s OR absolute_expires_at<=%s)",
            now,
            "expired",
            self._application,
            now,
            now,
        )
        await self._execute(
            cur,
            "UPDATE {sessions} SET renewal_state='uncertain',claim_owner=NULL,claim_until=NULL"
            " WHERE application=%s AND ended_at IS NULL AND renewal_state='claimed' AND claim_until<=%s",
            self._application,
            now,
        )
        await self._execute(
            cur,
            "DELETE FROM {attempts} WHERE application=%s AND expires_at<=%s",
            self._application,
            now,
        )

    async def sweep(self) -> None:
        async def work(cur: AsyncCursor[Any], now: datetime) -> None:
            await self._cleanup(cur, now)
            await self._execute(
                cur,
                "DELETE FROM {sessions} WHERE application=%s AND ended_at IS NOT NULL AND encrypted_renewal_key IS NULL"
                " AND least(ended_at, idle_expires_at, absolute_expires_at)<%s",
                self._application,
                now - timedelta(days=30),
            )

        await self._run(work, admin=True)
