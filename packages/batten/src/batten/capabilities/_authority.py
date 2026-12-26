from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol, cast

from batten.contracts import (
    Actor,
    EffectAuthority,
    ExecutionScope,
    running_authority,
)
from batten.secrets import (
    SecretRequirement,
    Secrets,
    SecretsError,
    SecretSource,
    create_secrets,
)
from batten.storage import Requirement, StorageError, in_assigned_namespace


class ScopeGate(Protocol):
    def scope_active(self, scope: ExecutionScope) -> bool: ...


class Capture(Protocol):
    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None: ...


class Guard(Protocol):
    async def allowed(self, operation: str) -> bool: ...


class PermissionGate:
    def __init__(self, gate: ScopeGate, guard: Guard) -> None:
        self._gate, self.guard = gate, guard

    def scope_active(self, scope: ExecutionScope) -> bool:
        return self._gate.scope_active(scope)


class ScopeAuthority:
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

    async def granted(self, operation: str) -> Mapping[str, object] | None:
        gate = self._gate
        if not isinstance(gate, PermissionGate):
            return None
        read = getattr(gate.guard, "params", None)
        found = await cast(Any, read)(operation) if callable(read) else None
        if not isinstance(found, Mapping):
            raise self._error("permission_denied", operation)
        return found

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, operation, scope.request_id, outcome, mutation
        )


class NoSource:
    async def read(self, key: str) -> str | None:
        return None


_SECRET_PURPOSE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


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
        label = purpose if _SECRET_PURPOSE.fullmatch(purpose) else "-"
        await self._capture.capture(
            scope.principal, f"secret:{label}", scope.request_id, outcome, False
        )


class _ProviderReads:
    def __init__(self, reader: str) -> None:
        self._reader = reader

    def _call(self, purpose: str) -> EffectAuthority:
        call = running_authority()
        if call is None:
            raise SecretsError("audit_unavailable", purpose)
        return call

    async def check(self, purpose: str) -> None:
        self._call(purpose)

    async def observe(self, purpose: str, outcome: str) -> None:
        operation = f"secret:{purpose}:host:{self._reader}"
        await self._call(purpose).observe(operation, outcome, False)


def provider_secrets(
    reader: str, bindings: Mapping[str, str], source: SecretSource
) -> Secrets:
    """Secrets a host provider reads for the capability call it is serving (CONTRACT-028).

    A read outside such a call is refused as `audit_unavailable`.
    """
    requirements = [SecretRequirement(purpose, reader) for purpose in bindings]
    return create_secrets(requirements, bindings, source, _ProviderReads(reader))


_EGRESS_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_EGRESS_MUTATIONS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class EgressAudit:
    def __init__(self, scope: ExecutionScope, capture: Capture):
        self._scope, self._capture = scope, capture

    async def observe(
        self,
        connection: str,
        method: str,
        status: int | str,
        duration_ms: int,
        *,
        host: str | None = None,
    ) -> None:
        scope = self._scope
        verb = method if method in _EGRESS_METHODS else "-"
        outcome = f"{verb} {status}" if host is None else f"{verb} {status} host={host}"
        await self._capture.capture(
            scope.principal,
            f"egress:{connection}",
            scope.request_id,
            outcome,
            verb in _EGRESS_MUTATIONS,
        )


_MUTATIONS = frozenset({"write", "delete"})
_IDENTITY_DOMAIN = b"batten.storage.identity/1"


class StorageAuthority:
    def __init__(
        self,
        gate: ScopeGate,
        scope: ExecutionScope,
        capture: Capture,
        requirement: Requirement,
        revision: str,
        assigned: bool = False,
    ) -> None:
        self._assigned = assigned
        self._gate, self._scope, self._capture = gate, scope, capture
        self._requirement = requirement
        self._resource = requirement.resource
        parts = (
            scope.principal.subject,
            scope.application.id,
            requirement.resource,
            revision,
        )
        self._identity = hmac.new(
            _IDENTITY_DOMAIN, "\0".join(parts).encode(), hashlib.sha256
        ).hexdigest()

    @property
    def subject(self) -> str:
        return self._scope.principal.subject

    @property
    def kind(self) -> str:
        return self._scope.principal.kind

    @property
    def identity(self) -> str:
        return self._identity

    async def check(self, operation: str, key: str, features: frozenset[str]) -> None:
        requirement = self._requirement
        if (
            operation not in requirement.operations
            or not features <= requirement.features
            or in_assigned_namespace(key) is not self._assigned
            or not self._gate.scope_active(self._scope)
        ):
            raise StorageError("denied")
        gate = self._gate
        guarded = f"storage:{operation}:{self._resource}"
        if isinstance(gate, PermissionGate) and not await gate.guard.allowed(guarded):
            raise StorageError("denied")

    async def observe(
        self,
        operation: str,
        code: str,
        effect: str,
        incident_id: str,
        metrics: Mapping[str, int | float | None],
    ) -> None:
        status = (
            code
            if code == "started"
            else _ok(metrics)
            if code == "complete"
            else f"{code} effect={effect} incident={incident_id}"
        )
        scope = self._scope
        await self._capture.capture(
            scope.principal,
            f"storage:{operation}:{self._resource}",
            scope.request_id,
            status,
            operation in _MUTATIONS,
        )


def _ok(metrics: Mapping[str, int | float | None]) -> str:
    moved = int(metrics.get("bytes_read") or 0) + int(metrics.get("bytes_written") or 0)
    return f"ok bytes={moved} items={int(metrics.get('returned_items') or 0)}"
