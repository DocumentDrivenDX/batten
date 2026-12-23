"""The gate's presence check for person-only operations (CONTRACT-037 rules 1 and 2)."""

from __future__ import annotations

from collections.abc import Sequence

from batten.contracts import (
    HostServices,
    Operation,
    OperationCall,
    PresenceVerifier,
)


def operations_by_id(
    operations: Sequence[Operation], presence: PresenceVerifier | None
) -> dict[str, Operation]:
    if presence is None and any(op.person_only for op in operations):
        raise ValueError("a person-only operation needs a presence verifier")
    return {op.id: op for op in operations}


async def presence_failure(
    operation: Operation, call: OperationCall, presence: PresenceVerifier | None
) -> str | None:
    """The refusal code for a call to `operation`, or `None` when it may go on. Every
    phase needs an assertion; a cursor or a confirmation, which the challenge does not
    name, is refused."""
    if not operation.person_only:
        return None
    if call.actor.kind != "person" or call.actor.delegation is not None:
        return "person_only"
    if call.cursor is not None or call.confirmation is not None:
        return "presence_unbound"
    if call.presence is None:
        return "presence_required"
    if presence is None:
        return "presence_invalid"
    return await presence.verify(call)


async def gate_failure(
    services: HostServices, operation: Operation, call: OperationCall
) -> tuple[str, str] | None:
    """The person's roles, then presence, before any entitlement read."""
    if not await services.identity.check(call.actor, operation.id):
        return "denied", "denied"
    refused = await presence_failure(operation, call, services.presence)
    if refused == "presence_unavailable":
        return "unavailable", refused
    return None if refused is None else ("denied", refused)
