"""The first admission of each person on a shared table installation (SD-035 3.4), on any
host: the row of whom the installation has admitted and its audit record, in one transaction."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Protocol

from batten.contracts import Actor, AuditFacts, Observations, audit_facts, audited

from ._door import AUDIT_UNAVAILABLE

FIRST_ADMISSION = "identity:first_admission"


class Seen(Protocol):
    """Whom a shared installation has admitted (`batten.postgres.identity`)."""

    async def first(
        self, subject: str, path: str, recorded: Callable[[], Awaitable[None]]
    ) -> bool: ...


class FirstAdmissions:
    """The first admission of each person on a shared table installation (SD-035 3.4): the
    row and its audit record, in one transaction, before the person's first call goes on. A
    failed write refuses the call. Who is known already is kept in memory as well."""

    def __init__(self, seen: Seen, log: Observations, limit: int = 4096) -> None:
        self._seen, self._log, self._limit = seen, log, limit
        self._known: set[str] = set()

    async def admit(self, actor: Actor, subject: str, path: str) -> str | None:
        """None once `subject` (a permanent id) has been recorded, else the reason."""
        if subject in self._known:
            return None
        facts = audit_facts() or AuditFacts()
        named = {**facts.attributes, "subject": subject, "path": path}

        async def recorded() -> None:
            with audited(replace(facts, attributes=named)):
                await self._log.capture(
                    actor, FIRST_ADMISSION, uuid.uuid4().hex, "admitted", False
                )

        try:
            await self._seen.first(subject, path, recorded)
        except Exception:
            return AUDIT_UNAVAILABLE
        if len(self._known) >= self._limit:
            self._known.clear()
        self._known.add(subject)
        return None
