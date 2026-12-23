"""The entitlement check an agent session runs under (CONTRACT-035)."""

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
    async def still_admitted(self, actor: HostActor) -> bool: ...

    @property
    def entitlements(self) -> Entitlements | None: ...


@dataclass(frozen=True)
class Refused:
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
        resource = self._resources.get(operation)
        if resource is None:
            return None
        kind, action = resource.kind, resource.action
        id = resource_id(resource, arguments)
        if id is None:
            return Refused("resource_required", kind, action, None)
        found = await self._entitlements.decide(actor, action, kind, id)
        known = found.allowed or bool(found.chain)
        if held and known and not any(i in held.get(k, ()) for k, i in found.chain):
            return Refused("outside_scope", kind, action, id)
        return None if found.allowed else Refused(found.reason, kind, action, id)
