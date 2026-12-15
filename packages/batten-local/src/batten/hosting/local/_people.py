"""What the local host answers when a job asks about a person."""

from __future__ import annotations

from collections.abc import Iterable
from typing import cast

from batten.asgi import LocalIdentities
from batten.capabilities import Person


class LocalRoster:
    """`people` without the revoked. An entry lists operations; its `roles` are optional, and
    without them the answer says that the roles are not known."""

    def __init__(self, identities: LocalIdentities) -> None:
        self._identities = identities

    async def person(self, subject: str) -> Person | None:
        entry = self._identities.entry(subject)
        if entry is None:
            return None
        roles = cast(Iterable[str], entry.get("roles", ()))
        return Person(subject, frozenset(roles), "roles" in entry)
