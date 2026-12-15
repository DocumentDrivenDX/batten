"""Run one ingress call inside a scope opened for its actor, as hooks require."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Protocol

from batten.contracts import Actor, ExecutionScope, OperationCall, OperationOutcome

Refuse = Callable[[OperationCall, str, str, str], Awaitable[OperationOutcome]]


class ScopedHost(Protocol):
    state: str
    admitted: bool

    async def open_scope(
        self, actor: Actor, request_id: str, *, operation: str | None = None
    ) -> ExecutionScope: ...
    async def close_scope(self, scope: ExecutionScope) -> object: ...
    async def invoke(self, call: OperationCall) -> OperationOutcome: ...


async def invoke_scoped(
    host: ScopedHost, call: OperationCall, refuse: Refuse
) -> OperationOutcome:
    """Open a scope for the call's actor, invoke in it and close it. A call that already
    has a scope, or reaches a host that is not admitted, goes to `invoke` unchanged, which
    refuses it for its own reason. With every scope taken, the call is refused as busy."""
    if call.scope is not None or host.state != "running" or not host.admitted:
        return await host.invoke(call)
    try:
        scope = await host.open_scope(
            call.actor, uuid.uuid4().hex, operation=call.operation
        )
    except RuntimeError:
        invocation = call.key or uuid.uuid4().hex
        return await refuse(call, invocation, "unavailable", "limit_exceeded")
    try:
        return await host.invoke(replace(call, scope=scope))
    finally:
        await host.close_scope(scope)
