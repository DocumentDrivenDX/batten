"""Whether the host still admits a person, for work that outlives the request they made."""

from __future__ import annotations

from batten.contracts import Actor, Identity, StandingIdentity


async def still_admitted(identity: Identity, actor: Actor) -> bool:
    """A batch actor is not asked about: the host made it, and its grants are checked at each
    call. An identity service that has no such answer is asked at each call only."""
    if actor.kind == "batch" or not isinstance(identity, StandingIdentity):
        return True
    return await identity.still_admitted(actor)
