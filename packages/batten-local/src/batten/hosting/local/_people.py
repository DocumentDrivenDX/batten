from __future__ import annotations

from collections.abc import Iterable
from typing import cast

from batten.asgi import LocalIdentities
from batten.capabilities import PeopleBindingConfig, Person


class LocalRoster:
    def __init__(self, identities: LocalIdentities, job_subject: str | None) -> None:
        self._identities, self._job_subject = identities, job_subject

    async def person(self, subject: str) -> Person | None:
        entry = self._identities.entry(subject)
        if entry is None or subject == self._job_subject:
            return None
        roles = cast(Iterable[str], entry.get("roles", ()))
        return Person(subject, frozenset(roles), "roles" in entry)


def bind_people(
    identities: LocalIdentities, job_subject: str | None
) -> PeopleBindingConfig:
    return PeopleBindingConfig(LocalRoster(identities, job_subject))
