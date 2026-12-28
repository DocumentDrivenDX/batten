from __future__ import annotations

from batten.contracts import Actor, Identity, PersonIdentity, StandingIdentity


async def still_admitted(identity: Identity, actor: Actor) -> bool:
    if actor.kind == "batch" or not isinstance(identity, StandingIdentity):
        return True
    return await identity.still_admitted(actor)


def permanent_person(identity: Identity, actor: Actor) -> str | None:
    if actor.kind != "person" or not isinstance(identity, PersonIdentity):
        return None
    return identity.permanent_id(actor)
