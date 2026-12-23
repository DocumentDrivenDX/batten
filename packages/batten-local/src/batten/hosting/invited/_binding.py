from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, cast

from batten.capabilities import Caller, InvitationsBindingConfig
from batten.capabilities.compose import LateGate
from batten.contracts import Actor, ExecutionScope, OperationCall, OperationOutcome
from batten.entitlements import Decision
from batten.invitations import (
    Admission,
    Allowance,
    Declaration,
    Invitation,
    InvitationError,
    Join,
    Joined,
    Scope,
    Store,
)
from batten.runtime import Host

from ._door import Runner, Who

_KEYS = uuid.UUID("6f1b52c4-3c55-4f0b-9a35-2a3f7c1d9e10")


@dataclass(frozen=True)
class InvitationsPlan:
    declaration: Declaration
    allowance: Allowance | None


def joined_operations(plan: InvitationsPlan | None) -> frozenset[str]:
    if plan is None or plan.allowance is None:
        return frozenset()
    return frozenset({plan.declaration.joined})


class LateHost(LateGate):
    def __init__(self) -> None:
        super().__init__()
        self._found: Host | None = None

    def bind(self, host: object) -> None:
        super().bind(cast(Host, host))
        self._found = host if isinstance(host, Host) else None

    async def decide(
        self,
        actor: Actor,
        action: str,
        kind: str,
        id: str,
        *,
        scope: ExecutionScope | None = None,
    ) -> Decision:
        found = None if self._found is None else self._found.entitlements
        if found is None:
            return Decision(False, "entitlement_unavailable")
        return await found.decide(actor, action, kind, id, scope=scope)

    def runner(self, operation: str, actor: Actor, seconds: float) -> Runner:
        async def run(admission: Admission) -> OperationOutcome:
            host = self._found
            if host is None:
                return OperationOutcome("failed", "", {}, "host_unavailable")
            text = f"{admission.invitation_id}:{admission.user_id}"
            key = uuid.uuid5(_KEYS, text).hex
            scope = await host.open_scope(
                actor,
                key,
                deadline_monotonic=host.services.monotonic() + seconds,
                operation=operation,
            )
            inputs = {
                "person": admission.person_id,
                "role": admission.role,
                "scope_kind": admission.scope.kind,
                "scope_id": admission.scope.id,
                "fields": dict(admission.fields),
            }
            issued = admission.joined_at.astimezone(UTC)
            try:
                outcome = await host.invoke(
                    OperationCall(
                        operation,
                        inputs,
                        actor,
                        key,
                        scope=scope,
                        issued_at=issued.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                    )
                )
            finally:
                await host.close_scope(scope)
            return outcome

        return run


def caller_of(
    people: Mapping[str, Mapping[str, Any]], who: Who
) -> Callable[[Actor], Awaitable[Caller | None]]:
    async def caller(actor: Actor) -> Caller | None:
        entry = people.get(actor.subject)
        if entry is None or actor.session is None or entry["id"] != actor.session:
            return None
        person = replace(who(actor), email=str(entry["email"]))
        return Caller(person, frozenset(entry["roles"]))

    return caller


class _Off:
    async def add(self, invitation: Invitation) -> None:
        raise InvitationError("not_enabled")

    async def get(self, id: str) -> Invitation | None:
        raise InvitationError("not_enabled")

    async def listed(self, scope: Scope) -> tuple[Invitation, ...]:
        raise InvitationError("not_enabled")

    async def join(self, join: Join) -> Joined:
        raise InvitationError("not_enabled")

    async def revoke(self, id: str, at: datetime) -> Invitation:
        raise InvitationError("not_enabled")

    async def admissions(self, user_id: str) -> tuple[Admission, ...]:
        raise InvitationError("not_enabled")

    async def remove(self, person_id: str, scope: Scope, at: datetime) -> int:
        raise InvitationError("not_enabled")


@dataclass(frozen=True)
class Served:
    caller: Callable[[Actor], Awaitable[Caller | None]]
    invited: Callable[[str], Mapping[str, Any] | None]


def invitations_config(
    plan: InvitationsPlan,
    store: Store | None,
    gate: LateGate,
    caller: Callable[[Actor], Awaitable[Caller | None]],
) -> InvitationsBindingConfig:
    entitled = gate if isinstance(gate, LateHost) else LateHost()
    found: Store = _Off() if store is None or plan.allowance is None else store
    return InvitationsBindingConfig(found, entitled, caller, plan.allowance)
