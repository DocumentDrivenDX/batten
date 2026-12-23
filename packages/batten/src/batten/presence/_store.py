"""The credential store port (CONTRACT-037 rule 8)."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from batten.presence._values import Credential, Pending, PendingKind


class CredentialStore(Protocol):
    async def add(self, credential: Credential) -> bool: ...

    async def credential(self, credential_id: bytes) -> Credential | None: ...

    async def credentials(self, subject: str) -> tuple[Credential, ...]: ...

    async def used(
        self, credential_id: bytes, expected: int, sign_count: int, at: datetime
    ) -> bool: ...

    async def mark_suspect(self, credential_id: bytes) -> None: ...

    async def remove(self, credential_id: bytes, at: datetime) -> None: ...

    async def hold(self, pending: Pending, limit: int) -> None: ...

    async def look(self, kind: PendingKind, key: bytes) -> Pending | None: ...

    async def take(self, kind: PendingKind, key: bytes) -> Pending | None: ...
