"""One scope-bound authority for every capability: live-lease check and required audit."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from batten.contracts import Actor, ExecutionScope
from batten.secrets import SecretsError


class ScopeGate(Protocol):
    """Answers whether a scope's lease is still live; `batten.runtime.Host` does."""

    def scope_active(self, scope: ExecutionScope) -> bool: ...


class Capture(Protocol):
    """The host's required audit capture (`batten.contracts.Observations`)."""

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None: ...


class Guard(Protocol):
    """The use-time permission check: whether the ledger currently allows an operation."""

    async def allowed(self, operation: str) -> bool: ...


class PermissionGate:
    """A scope gate that also carries the ledger check, applied by every `ScopeAuthority`."""

    def __init__(self, gate: ScopeGate, guard: Guard) -> None:
        self._gate, self.guard = gate, guard

    def scope_active(self, scope: ExecutionScope) -> bool:
        return self._gate.scope_active(scope)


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
        gate = self._gate
        if isinstance(gate, PermissionGate) and not await gate.guard.allowed(operation):
            raise self._error("permission_denied", operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, operation, scope.request_id, outcome, mutation
        )


class NoSource:
    async def read(self, key: str) -> str | None:
        return None


class SecretsAuthority:
    def __init__(self, gate: ScopeGate, scope: ExecutionScope, capture: Capture):
        self._gate, self._scope, self._capture = gate, scope, capture

    async def check(self, purpose: str) -> None:
        if not self._gate.scope_active(self._scope):
            raise SecretsError("permission_denied", purpose)
        gate = self._gate
        if isinstance(gate, PermissionGate) and not await gate.guard.allowed(
            f"secret:{purpose}"
        ):
            raise SecretsError("permission_denied", purpose)

    async def observe(self, purpose: str, outcome: str) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, f"secret:{purpose}", scope.request_id, outcome, False
        )


class EgressAudit:
    def __init__(self, scope: ExecutionScope, capture: Capture):
        self._scope, self._capture = scope, capture

    async def observe(
        self, connection: str, method: str, status: int | str, duration_ms: int
    ) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal,
            f"egress:{connection}",
            scope.request_id,
            f"{method} {status}",
            method != "GET",
        )
