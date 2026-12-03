"""One scope-bound authority for every capability: live-lease check and required audit."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from batten.contracts import Actor, ExecutionScope


class ScopeGate(Protocol):
    """Answers whether a scope's lease is still live; `batten.runtime.Host` does."""

    def scope_active(self, scope: ExecutionScope) -> bool: ...


class Capture(Protocol):
    """The host's required audit capture (`batten.contracts.Observations`)."""

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None: ...


class ScopeAuthority:
    """`error` builds the capability's own `permission_denied` refusal."""

    def __init__(
        self,
        gate: ScopeGate,
        scope: ExecutionScope,
        capture: Capture,
        error: Callable[[str, str], Exception],
    ) -> None:
        self._gate, self._scope, self._capture, self._error = (
            gate,
            scope,
            capture,
            error,
        )

    async def check(self, operation: str) -> None:
        if not self._gate.scope_active(self._scope):
            raise self._error("permission_denied", operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, operation, scope.request_id, outcome, mutation
        )
