from __future__ import annotations

from collections.abc import Callable
from typing import Any

from batten.contracts import Actor
from batten.umf_postgres.signing import person

from ._admission import permanent
from .identity import DatabricksPersonIdentities


def signed_person(identities: DatabricksPersonIdentities) -> Callable[[Actor], Any]:
    def identify(actor: Actor) -> Any:
        found = permanent(identities, actor)
        entry = identities.effective_people.get(actor.subject)
        if found is None or entry is None:
            return None
        try:
            return person(found[0], [str(role) for role in entry["roles"]])
        except ValueError:
            return None

    return identify


__all__ = ["signed_person"]
