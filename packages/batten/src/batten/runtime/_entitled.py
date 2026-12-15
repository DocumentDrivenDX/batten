"""The entitlement check of one call, before its provider sees it (CONTRACT-035)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager

from batten.contracts import Operation, OperationCall, OperationOutcome, resource_id
from batten.entitlements import Entitlements, EntitlementSource

from ._audit import outcome_code


def bind_entitlements(
    source: EntitlementSource | None,
    operations: Mapping[str, Operation],
    resolve: Callable[[OperationCall], Awaitable[OperationOutcome]],
) -> Entitlements | None:
    """The host's decisions. An operation that declares a resource cannot be served
    without them."""
    if source is not None:
        return Entitlements(source, operations, resolve)
    if any(operation.resource is not None for operation in operations.values()):
        raise ValueError("an operation declares a resource; entitlements needed")
    return None


async def entitlement_failure(
    entitlements: Entitlements | None,
    operation: Operation,
    call: OperationCall,
    span: AbstractAsyncContextManager[None],
) -> tuple[str, str] | None:
    """The refusal, or None when the caller may act on the resource the call names. What the
    check reads belongs to `span`, and the call's record still names the operation's own."""
    resource = operation.resource
    if entitlements is None or resource is None or call.actor.kind == "batch":
        return (
            None  # a job is decided by its declared grants, which were checked already
        )
    id = resource_id(resource, call.inputs)
    if id is None:
        return "invalid", "resource_required"
    try:
        with outcome_code(None):  # a copy of the facts, so this span is not the call's
            async with span:
                found = await entitlements.decide(
                    call.actor, resource.action, resource.kind, id, scope=call.scope
                )
    except Exception:  # `decide` never raises: the span could not be recorded
        return "unavailable", "entitlement_unavailable"
    if found.allowed:
        return None
    unavailable = found.reason == "entitlement_unavailable"
    return "unavailable" if unavailable else "denied", found.reason
