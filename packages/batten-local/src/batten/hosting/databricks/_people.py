"""What a Databricks host answers when a job asks about a person."""

from __future__ import annotations

from typing import cast

from batten.capabilities import PeopleError, Person

from ._deployment import Deployment
from ._documents import identity_form


class PinnedRoster:
    """The people of the approved environment this process was started with. Nothing is read
    from the workspace, so a person deactivated there is still in it until the environment
    changes. Groups are read only with a person's own token, so when a group can grant a role
    the listed roles may be too few. Where a group admits people, whether somebody off the
    roster is in it cannot be known here: the answer is `not_known`, never None. The service
    principal is not a person."""

    def __init__(self, deployment: Deployment) -> None:
        self._people = deployment.identities
        self._complete = not deployment.group_roles
        self._admitting = bool(deployment.admitting)

    async def person(self, subject: str) -> Person | None:
        entry = self._people.get(subject)
        if entry is None and self._admitting and identity_form(subject, "0@0"):
            raise PeopleError("not_known")
        if entry is None or not subject.startswith("user:"):
            return None
        roles = frozenset(cast(list[str], entry["roles"]))
        return Person(subject, roles, self._complete)
