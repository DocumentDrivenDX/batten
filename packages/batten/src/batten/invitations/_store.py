from __future__ import annotations

from datetime import datetime
from typing import Protocol

from ._values import Admission, Invitation, Join, Joined, Scope


class Store(Protocol):
    """Where a host keeps invitations and the people they admitted. Every provider passes the
    conformance suite. A provider refuses with `InvitationError`, and raises anything else only
    when it cannot be read or written."""

    async def add(self, invitation: Invitation) -> None:
        """Keep a new invitation. An id already kept is refused `duplicate`."""
        ...

    async def get(self, id: str) -> Invitation | None: ...

    async def listed(self, scope: Scope) -> tuple[Invitation, ...]:
        """The invitations for `scope`, oldest first."""
        ...

    async def join(self, join: Join) -> Joined:
        """Decide `join` with `decide` and record a new admission, as one step: two joins of an
        invitation with one use left never both succeed. A join that `decide` lets in, new or
        not, is given to `join.recorded` within that step, and is not kept when it raises."""
        ...

    async def revoke(self, id: str, at: datetime) -> Invitation:
        """Mark the invitation revoked, once; a second revoke keeps the first time. Unknown ids
        are refused `invitation_unknown`."""
        ...

    async def admissions(self, user_id: str) -> tuple[Admission, ...]:
        """Every admission with the platform's `user_id`, removed ones included, oldest first."""
        ...

    async def remove(self, person_id: str, scope: Scope, at: datetime) -> int:
        """Mark the person's live admissions to `scope` removed, once each, and say how many."""
        ...
