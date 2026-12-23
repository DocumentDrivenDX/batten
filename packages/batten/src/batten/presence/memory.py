"""A credential store in memory, for one process (tests and the local host)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from batten.presence._values import Credential, Pending, PendingKind

__all__ = ["MemoryCredentialStore"]


class MemoryCredentialStore:
    def __init__(self) -> None:
        self._credentials: dict[bytes, Credential] = {}
        self._pending: dict[tuple[PendingKind, bytes], Pending] = {}

    async def add(self, credential: Credential) -> bool:
        if credential.id in self._credentials:
            return False
        self._credentials[credential.id] = credential
        return True

    async def credential(self, credential_id: bytes) -> Credential | None:
        return self._credentials.get(credential_id)

    async def credentials(self, subject: str) -> tuple[Credential, ...]:
        return tuple(
            c for c in self._credentials.values() if c.subject == subject and c.usable
        )

    async def used(
        self, credential_id: bytes, expected: int, sign_count: int, at: datetime
    ) -> bool:
        found = self._credentials.get(credential_id)
        if found is None or found.sign_count != expected or not found.usable:
            return False
        self._credentials[credential_id] = replace(
            found, sign_count=sign_count, last_used_at=at
        )
        return True

    async def mark_suspect(self, credential_id: bytes) -> None:
        found = self._credentials.get(credential_id)
        if found is not None:
            self._credentials[credential_id] = replace(found, suspect=True)

    async def remove(self, credential_id: bytes, at: datetime) -> None:
        found = self._credentials.get(credential_id)
        if found is not None and found.removed_at is None:
            self._credentials[credential_id] = replace(found, removed_at=at)

    async def hold(self, pending: Pending, limit: int) -> None:
        self._pending = {
            k: p for k, p in self._pending.items() if p.expires_at > pending.created_at
        }
        same = sorted(
            (
                p
                for p in self._pending.values()
                if (p.kind, p.subject, p.session)
                == (pending.kind, pending.subject, pending.session)
            ),
            key=lambda p: p.created_at,
        )
        for old in same[: max(0, len(same) - limit + 1)]:
            self._pending.pop((old.kind, old.key), None)
        self._pending[(pending.kind, pending.key)] = pending

    async def look(self, kind: PendingKind, key: bytes) -> Pending | None:
        return self._pending.get((kind, key))

    async def take(self, kind: PendingKind, key: bytes) -> Pending | None:
        return self._pending.pop((kind, key), None)
