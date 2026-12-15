"""How long one call may take: the host's default, or an operation's own capped limit."""

from __future__ import annotations

import math
from typing import Protocol

from batten.contracts import (
    ExecutionScope,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
)
from batten.runtime._selected_session import SelectedSession


class _ScopedHost(Protocol):
    config: HostConfig
    services: HostServices
    state: str
    admitted: bool
    _scopes: dict[str, ExecutionScope]
    _draining_scopes: set[str]
    _scope_resources: dict[str, SelectedSession]


def _positive(value: float) -> bool:
    return type(value) in {int, float} and math.isfinite(value) and value > 0


def check_limits(config: HostConfig) -> None:
    ceiling = config.max_operation_seconds
    declared = [op.timeout_seconds for op in config.operations]
    if (
        type(config.max_concurrency) is not int
        or config.max_concurrency < 1
        or not _positive(config.timeout_seconds)
        or not all(_positive(n) for n in declared if n is not None)
        or (ceiling is not None and not _positive(ceiling))
        or (ceiling is not None and ceiling < config.timeout_seconds)
    ):
        raise ValueError("positive host limits required")


def call_limit(config: HostConfig, operation: Operation | None) -> float:
    """What the operation declares, up to the operator's ceiling; else the default."""
    if operation is None or operation.timeout_seconds is None:
        return config.timeout_seconds
    ceiling = config.max_operation_seconds or config.timeout_seconds
    return min(operation.timeout_seconds, ceiling)


def scope_limits(
    host: _ScopedHost, call: OperationCall, timeout: float
) -> tuple[float, tuple[str, str] | None]:
    """How long the call may still take, and why its scope or the host refuses it."""
    scope = call.scope
    if host.state != "running" or not host.admitted:
        return timeout, ("denied", "not_admitted")
    now = host.services.monotonic()
    if scope is None:
        failure = None if math.isfinite(now) else ("unavailable", "clock_invalid")
        return timeout, failure
    if (
        host._scopes.get(scope.lease_id) is not scope
        or scope.lease_id in host._draining_scopes
    ):
        return timeout, ("denied", "scope_invalid")
    if (
        scope.application != host.config.artifact
        or scope.principal != call.actor
        or not scope.request_id
        or not scope.lease_id
        or not math.isfinite(scope.deadline_monotonic)
    ):
        return timeout, ("denied", "scope_invalid")
    remaining = scope.deadline_monotonic - now
    if remaining <= 0 or not math.isfinite(remaining):
        code = "deadline_exceeded" if math.isfinite(remaining) else "clock_invalid"
        return timeout, ("unavailable", code)
    failure = None
    if scope.consistency == "request-snapshot-1" and (
        scope.lease_id not in host._scope_resources
        or not host._scope_resources[scope.lease_id].active
    ):
        failure = ("invalid", "selected_session_inactive")
    return min(timeout, remaining), failure
