"""The credential store port (CONTRACT-037 rule 8)."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from batten.presence._values import Credential, Pending, PendingKind


class CredentialStore(Protocol):
    async def add(self, credential: Credential) -> bool:
        """Store a new credential; `False` when its id is already known."""
        ...

    async def credential(self, credential_id: bytes) -> Credential | None: ...

    async def credentials(self, subject: str) -> tuple[Credential, ...]:
        """The subject's credentials that are neither removed nor suspect."""
        ...

    async def used(
        self, credential_id: bytes, sign_count: int, at: datetime
    ) -> None: ...

    async def mark_suspect(self, credential_id: bytes) -> None: ...

    async def remove(self, credential_id: bytes, at: datetime) -> None: ...

    async def hold(self, pending: Pending, limit: int) -> None:
        """Keep `pending`; past `limit` of one subject and kind, drop the oldest."""
        ...

    async def look(self, kind: PendingKind, key: bytes) -> Pending | None: ...

    async def take(self, kind: PendingKind, key: bytes) -> Pending | None:
        """Remove and return the pending entry; two takers of one key get it once."""
        ...
