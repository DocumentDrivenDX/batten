"""What the local host answers when a job asks about a person."""

from __future__ import annotations

from collections.abc import Iterable
from typing import cast

from batten.asgi import LocalIdentities
from batten.capabilities import PeopleBindingConfig, Person


class LocalRoster:
    """`people` without the revoked and without the job's own subject, which is the application
    and not a person. An entry lists operations; its `roles` are optional, and without them the
    answer says that the roles are not known."""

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
