from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from ._store import (
    Attempt,
    EndReason,
    NewSession,
    Outcome,
    RenewalClaim,
    RenewalKeys,
    RenewalStatus,
    Revocation,
    Session,
    StoredSession,
    claim_record,
    complete_record,
    handle_hash,
    new_record,
    revocation,
)


@dataclass(frozen=True)
class Issuer:
    client_id: str
    roles: tuple[str, ...]
    removed: bool = False


@dataclass
class MemorySignInData:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    issuers: dict[tuple[str, str], Issuer] = field(default_factory=dict)
    attempts: dict[tuple[str, str], Attempt] = field(default_factory=dict)
    sessions: dict[tuple[str, str], StoredSession] = field(default_factory=dict)
    group_roles: dict[tuple[str, str, str], tuple[str, ...]] = field(
        default_factory=dict
    )
    roster: dict[tuple[str, str, str], tuple[str, ...]] = field(default_factory=dict)


class MemorySignInStore:
    def __init__(
        self,
        application: str,
        keys: RenewalKeys | None = None,
        *,
        data: MemorySignInData | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        lease: timedelta = timedelta(seconds=30),
    ) -> None:
        if lease <= timedelta(0):
            raise ValueError("invalid renewal lease")
        self._application, self._keys = application, keys
        self._data = data if data is not None else MemorySignInData()
        self._clock, self._lease = clock, lease

    def _active(self, issuer: str) -> Issuer | None:
        found = self._data.issuers.get((self._application, issuer))
        return found if found is not None and not found.removed else None

    def _scope(self, hashed: str) -> tuple[str, str]:
        return self._application, hashed

    async def register_issuer(
        self, issuer: str, client_id: str, roles: tuple[str, ...]
    ) -> None:
        async with self._data.lock:
            key = self._scope(issuer)
            found = self._data.issuers.setdefault(key, Issuer(client_id, roles))
            if found.removed:
                raise ValueError("issuer removed")
            if found.client_id != client_id:
                raise ValueError(
                    f"issuer client id changed from {found.client_id} to {client_id}"
                )

    async def configure_roles(
        self,
        issuer: str,
        allowed: tuple[str, ...],
        groups: Mapping[str, tuple[str, ...]],
        roster: Mapping[str, tuple[str, ...]],
    ) -> None:
        async with self._data.lock:
            found = self._active(issuer)
            if found is None:
                raise ValueError("issuer unavailable")
            self._data.issuers[self._scope(issuer)] = replace(found, roles=allowed)
            for table, entries in (
                (self._data.group_roles, groups),
                (self._data.roster, roster),
            ):
                for key in list(table):
                    if key[:2] == self._scope(issuer):
                        del table[key]
                table.update({
                    (self._application, issuer, subject): roles
                    for subject, roles in entries.items()
                })

    async def create_attempt(
        self, state: str, issuer: str, nonce: str, verifier: str, return_path: str
    ) -> bool:
        hashed = handle_hash(state)
        async with self._data.lock:
            now = self._clock()
            if hashed is None or self._active(issuer) is None:
                return False
            count = sum(
                k[0] == self._application and a.expires_at > now
                for k, a in self._data.attempts.items()
            )
            key = self._scope(hashed)
            if count >= 10_000 or key in self._data.attempts:
                return False
            self._data.attempts[key] = Attempt(
                issuer, nonce, verifier, return_path, now + timedelta(minutes=10)
            )
            return True

    async def consume_attempt(self, state: str, issuer: str) -> Attempt | None:
        hashed = handle_hash(state)
        if hashed is None:
            return None
        async with self._data.lock:
            key = self._scope(hashed)
            attempt = self._data.attempts.get(key)
            if (
                attempt is None
                or attempt.issuer != issuer
                or attempt.expires_at <= self._clock()
                or self._active(issuer) is None
            ):
                return None
            return self._data.attempts.pop(key)

    async def create_session(
        self, handle: str, value: NewSession, previous: str | None = None
    ) -> bool:
        hashed = handle_hash(handle)
        async with self._data.lock:
            now = self._clock()
            if (
                hashed is None
                or self._active(value.issuer) is None
                or self._scope(hashed) in self._data.sessions
            ):
                return False
            row = new_record(self._application, hashed, value, now, self._keys)
            old = handle_hash(previous) if previous else None
            if old is not None:
                self._end(old, now, "replaced")
            self._data.sessions[self._scope(hashed)] = row
            live = []
            for key, other in self._data.sessions.items():
                if (
                    key[0] != self._application
                    or (other.session.issuer, other.session.subject)
                    != (value.issuer, value.subject)
                    or other.ended_at is not None
                ):
                    continue
                if other.expired(now):
                    self._end(key[1], now, "expired")
                else:
                    live.append((other.session.created_at, key[1]))
            for _, evicted in sorted(
                live, key=lambda item: (item[1] == hashed, *item), reverse=True
            )[20:]:
                self._end(evicted, now, "evicted")
            return True

    def _end(self, hashed: str, now: datetime, reason: EndReason) -> Revocation | None:
        key = self._scope(hashed)
        row = self._data.sessions.get(key)
        if row is None or row.ended_at is not None:
            return None
        self._data.sessions[key] = row.end(now, reason)
        if reason in ("sign_out", "person_end", "issuer_removed"):
            return revocation(self._application, hashed, row, self._keys)
        return None

    def _live(self, hashed: str, now: datetime) -> StoredSession | str:
        row = self._data.sessions.get(self._scope(hashed))
        if row is None:
            return "no_session"
        if self._active(row.session.issuer) is None:
            self._end(hashed, now, "issuer_removed")
            return "issuer_removed"
        if row.ended_at is not None:
            return "session_ended"
        if row.expired(now):
            self._end(hashed, now, "expired")
            return "session_expired"
        return row

    async def identify(self, handle: str) -> Session | str:
        hashed = handle_hash(handle)
        if hashed is None:
            return "malformed"
        async with self._data.lock:
            now = self._clock()
            row = self._live(hashed, now)
            if isinstance(row, str):
                return row
            session = row.session
            if session.last_seen + timedelta(minutes=1) <= now:
                session = replace(
                    session, last_seen=now, idle_expires_at=now + row.idle
                )
                self._data.sessions[self._scope(hashed)] = replace(row, session=session)
            issuer = self._data.issuers[self._scope(session.issuer)]
            roles = set(
                self._data.roster.get(
                    (self._application, session.issuer, session.subject), ()
                )
            )
            for group in session.groups:
                roles.update(
                    self._data.group_roles.get(
                        (self._application, session.issuer, group), ()
                    )
                )
            return replace(
                session,
                allowed_roles=issuer.roles,
                roles=tuple(sorted(roles.intersection(issuer.roles))),
            )

    async def end_session(self, handle: str) -> Revocation | None:
        hashed = handle_hash(handle)
        if hashed is None:
            return None
        async with self._data.lock:
            now = self._clock()
            if isinstance(self._live(hashed, now), str):
                return None
            return self._end(hashed, now, "sign_out")

    def _end_matching(
        self, issuer: str, subject: str | None, reason: EndReason
    ) -> tuple[Revocation, ...]:
        now = self._clock()
        result = []
        for key, row in self._data.sessions.items():
            if (
                key[0] == self._application
                and row.session.issuer == issuer
                and (subject is None or row.session.subject == subject)
            ):
                credential = self._end(
                    key[1], now, "expired" if row.expired(now) else reason
                )
                if credential is not None:
                    result.append(credential)
        return tuple(result)

    async def end_person(self, issuer: str, subject: str) -> tuple[Revocation, ...]:
        async with self._data.lock:
            return self._end_matching(issuer, subject, "person_end")

    async def remove_issuer(self, issuer: str) -> tuple[Revocation, ...]:
        async with self._data.lock:
            found = self._active(issuer)
            if found is None:
                return ()
            self._data.issuers[self._scope(issuer)] = replace(found, removed=True)
            for key, attempt in list(self._data.attempts.items()):
                if key[0] == self._application and attempt.issuer == issuer:
                    del self._data.attempts[key]
            return self._end_matching(issuer, None, "issuer_removed")

    def _cleanup(self, now: datetime) -> None:
        for key, row in self._data.sessions.items():
            if key[0] != self._application or row.ended_at is not None:
                continue
            if row.expired(now):
                self._end(key[1], now, "expired")
            else:
                self._data.sessions[key] = replace(
                    row, renewal=row.renewal.expire_claim(now)
                )
        for key, attempt in list(self._data.attempts.items()):
            if key[0] == self._application and attempt.expires_at <= now:
                del self._data.attempts[key]

    async def cleanup(self) -> None:
        async with self._data.lock:
            self._cleanup(self._clock())

    async def sweep(self) -> None:
        async with self._data.lock:
            now = self._clock()
            self._cleanup(now)
            for key, row in list(self._data.sessions.items()):
                if (
                    key[0] == self._application
                    and row.ended_at is not None
                    and min(
                        row.ended_at,
                        row.session.idle_expires_at,
                        row.session.absolute_expires_at,
                    )
                    < now - timedelta(days=30)
                ):
                    del self._data.sessions[key]

    async def renewal_status(self, handle: str) -> RenewalStatus:
        hashed = handle_hash(handle)
        if hashed is None:
            return RenewalStatus(0, "malformed")
        async with self._data.lock:
            now = self._clock()
            row = self._live(hashed, now)
            if isinstance(row, str):
                return RenewalStatus(0, row)
            record = row.renewal.expire_claim(now)
            self._data.sessions[self._scope(hashed)] = replace(row, renewal=record)
            return record.status()

    async def claim(self, handle: str, generation: int) -> RenewalClaim | RenewalStatus:
        hashed = handle_hash(handle)
        if hashed is None:
            return RenewalStatus(0, "malformed")
        async with self._data.lock:
            now = self._clock()
            row = self._live(hashed, now)
            if isinstance(row, str):
                return RenewalStatus(0, row)
            updated, result = claim_record(
                self._application, hashed, row, generation, now, self._lease, self._keys
            )
            self._data.sessions[self._scope(hashed)] = updated
            return result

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
        async with self._data.lock:
            now = self._clock()
            row = self._live(hashed, now)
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
            self._data.sessions[self._scope(hashed)] = updated
            return result
