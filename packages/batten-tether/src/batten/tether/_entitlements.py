"""The entitlement check an agent session runs under (CONTRACT-035, Binding to Tether).

When the host declares `batten.entitlements`, batten asks its `decide` ahead of the
application's own hook: at every gate, whether the person still holds every resource the session
is about; at dispatch, also whether the record the call names is one of those resources or lies
below one, and whether the person may act on it. The gates of one turn, of one read of its
result and of one follower's stream may reuse an allowed answer for one second. A dispatch
always asks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import Actor as HostActor
from batten.contracts import AuditFacts, Operation, call_facts, resource_id
from batten.entitlements import Entitlements

from ._follow import Reuse
from ._tools import InvokingHost

UNAVAILABLE = "entitlement_unavailable"
SLOTS = tuple((f"resource_{name}", name) for name in ("kind", "action", "id"))


class EntitledHost(InvokingHost, Protocol):
    """A host that says whether it has entitlements, and whether it still admits a person, so
    that neither check is ever left out."""

    async def still_admitted(self, actor: HostActor) -> bool: ...

    @property
    def entitlements(self) -> Entitlements | None: ...


@dataclass(frozen=True)
class Refused:
    """`reason` is the CONTRACT-035 code, for the audit frame only."""

    reason: str
    kind: str
    action: str
    id: str | None

    @property
    def unavailable(self) -> bool:
        return self.reason == UNAVAILABLE

    @property
    def facts(self) -> AuditFacts:
        return call_facts(
            SLOTS, {"kind": self.kind, "action": self.action, "id": self.id}
        )


class SessionEntitlements:
    def __init__(
        self, entitlements: Entitlements, operations: Sequence[Operation]
    ) -> None:
        self._entitlements = entitlements
        self._resources = {op.id: op.resource for op in operations}

    async def held(
        self,
        actor: HostActor,
        held: Mapping[str, Sequence[str]],
        session_id: str = "",
        reuse: Reuse | None = None,
    ) -> Refused | None:
        """The first resource of the session that the person no longer holds. `reuse` is given
        at a turn's own policy gates and at the read gates of its result and of a follower, never
        at dispatch."""
        action = self._entitlements.settings.held_action
        for kind, ids in held.items():
            for id in ids:
                key = (actor, session_id, kind, id)
                asked = 0.0 if reuse is None else reuse.now()
                if reuse is not None and reuse.allowed(key):
                    continue
                found = await self._entitlements.decide(actor, action, kind, id)
                if not found.allowed:
                    return Refused(found.reason, kind, action, id)
                if reuse is not None:
                    reuse.keep(key, asked)
        return None

    async def record(
        self,
        actor: HostActor,
        held: Mapping[str, Sequence[str]],
        operation: str,
        arguments: Mapping[str, object],
    ) -> Refused | None:
        """The record a call names. The resolved chain decides whether it is in scope, never
        the arguments. A session that holds nothing is decided as a plain call is."""
        resource = self._resources.get(operation)
        if resource is None:
            return None
        kind, action = resource.kind, resource.action
        id = resource_id(resource, arguments)
        if id is None:
            return Refused("resource_required", kind, action, None)
        found = await self._entitlements.decide(actor, action, kind, id)
        # A record that was not resolved is refused as `decide` says. A batch actor is allowed
        # without resolving it, and then nothing shows that it is in scope.
        known = found.allowed or bool(found.chain)
        if held and known and not any(i in held.get(k, ()) for k, i in found.chain):
            return Refused("outside_scope", kind, action, id)
        return None if found.allowed else Refused(found.reason, kind, action, id)
