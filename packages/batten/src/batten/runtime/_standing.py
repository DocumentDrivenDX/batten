from __future__ import annotations

from batten.contracts import Actor, Identity, StandingIdentity


async def still_admitted(identity: Identity, actor: Actor) -> bool:
    if actor.kind == "batch" or not isinstance(identity, StandingIdentity):
        return True
    return await identity.still_admitted(actor)
