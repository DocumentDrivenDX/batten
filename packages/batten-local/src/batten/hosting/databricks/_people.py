"""What a Databricks host answers when a job asks about a person."""

from __future__ import annotations

from typing import cast

from batten.capabilities import PeopleError, Person

from ._deployment import Deployment
from ._documents import identity_form
from ._invited import Served


class PinnedRoster:
    """The people of the approved environment this process was started with. Nothing is read
    from the workspace, so a person deactivated there is still in it until the environment
    changes. Groups are read only with a person's own token, so when a group can grant a role
    the listed roles may be too few. Where a group admits people, whether somebody off the
    roster is in it cannot be known here: the answer is `not_known`, never None. The service
    principal is not a person.

    Where invitations admit people, `served.invited` gives the entry of somebody an invitation
    admitted at their last read, with the roles of their live admissions (SD-034 5.6). Anybody
    else off the roster is `not_known`: an invited person who has not been seen lately may
    still hold an admission."""

    def __init__(
        self,
        deployment: Deployment,
        served: Served | None = None,
    ) -> None:
        self._people = deployment.identities
        self._complete = not deployment.group_roles
        plan = deployment.invitations
        inviting = plan is not None and plan.allowance is not None
        self._admitting = bool(deployment.admitting) or inviting
        self._invited = None if served is None else served.invited

    async def person(self, subject: str) -> Person | None:
        entry = self._people.get(subject)
        if entry is None and self._invited is not None:
            found = self._invited(subject)
            if found is not None:
                return Person(subject, frozenset(found["roles"]), True)
        if entry is None and self._admitting and identity_form(subject, "0@0"):
            raise PeopleError("not_known")
        if entry is None or not subject.startswith("user:"):
            return None
        roles = frozenset(cast(list[str], entry["roles"]))
        return Person(subject, roles, self._complete)
