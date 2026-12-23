"""Invitations held in memory, for tests and the local host."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime

from batten.invitations import (
    Admission,
    Invitation,
    InvitationError,
    Join,
    Joined,
    Scope,
    decide,
    parse_token,
)

__all__ = ["MemoryStore"]


class MemoryStore:
    """A `batten.invitations.Store` in one process. It does no I/O."""

    def __init__(self) -> None:
        self._invitations: dict[str, Invitation] = {}
        self._admissions: list[Admission] = []
        self._lock = asyncio.Lock()

    async def add(self, invitation: Invitation) -> None:
        async with self._lock:
            if invitation.id in self._invitations:
                raise InvitationError("duplicate")
            self._invitations[invitation.id] = invitation

    async def get(self, id: str) -> Invitation | None:
        return self._invitations.get(id)

    async def listed(self, scope: Scope) -> tuple[Invitation, ...]:
        found = [i for i in self._invitations.values() if i.scope == scope]
        return tuple(sorted(found, key=lambda i: (i.created_at, i.id)))

    async def join(self, join: Join) -> Joined:
        id, secret = parse_token(join.token)
        async with self._lock:
            invitation = self._invitations.get(id)
            person = join.person
            known = tuple(
                a
                for a in self._admissions
                if a.subject == person.subject or a.user_id == person.user_id
            )
            uses = sum(1 for a in self._admissions if a.invitation_id == id)
            joined = decide(join, invitation, secret, known, uses)
            if join.recorded is not None:
                await join.recorded(joined)
            if joined.new:
                self._admissions.append(joined.admission)
            return joined

    async def revoke(self, id: str, at: datetime) -> Invitation:
        async with self._lock:
            invitation = self._invitations.get(id)
            if invitation is None:
                raise InvitationError("invitation_unknown")
            if invitation.revoked_at is None:
                invitation = replace(invitation, revoked_at=at)
                self._invitations[id] = invitation
            return invitation

    async def admissions(self, user_id: str) -> tuple[Admission, ...]:
        return tuple(a for a in self._admissions if a.user_id == user_id)

    async def remove(self, person_id: str, scope: Scope, at: datetime) -> int:
        async with self._lock:
            count = 0
            for n, a in enumerate(self._admissions):
                if (
                    a.person_id == person_id
                    and a.scope == scope
                    and a.removed_at is None
                ):
                    self._admissions[n] = replace(a, removed_at=at)
                    count += 1
            return count
