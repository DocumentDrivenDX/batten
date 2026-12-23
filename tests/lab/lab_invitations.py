"""The lab's invitations: sam owns one report, on the in-memory store."""

from datetime import timedelta

from batten.capabilities import Caller, InvitationsBindingConfig
from batten.entitlements import Decision
from batten.invitations import Allowance, Person
from batten.invitations.memory import MemoryStore

SAM = Person("sam", "u-sam", "sam@example.test")


class Owns:
    """Sam may invite to report `r-1`; nobody may to anything else."""

    async def decide(self, actor, action, kind, id, *, scope=None):
        allowed = (actor.subject, action, kind, id) == (
            "sam",
            "invite",
            "report",
            "r-1",
        )
        return Decision(allowed, "allowed" if allowed else "not_entitled")


async def caller(actor):
    return Caller(SAM, frozenset({"owner"})) if actor.subject == "sam" else None


def invitations_binding() -> InvitationsBindingConfig:
    return InvitationsBindingConfig(
        MemoryStore(), Owns(), caller, Allowance(timedelta(days=30), 50)
    )
