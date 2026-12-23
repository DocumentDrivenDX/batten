"""How long one call may take: the host's default, an operation's own capped limit, or a job's."""

from __future__ import annotations

import math
from typing import Protocol

from batten.contracts import (
    Actor,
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
    ceilings = (config.max_operation_seconds, config.max_job_seconds)
    declared = [op.timeout_seconds for op in config.operations]
    if (
        type(config.max_concurrency) is not int
        or config.max_concurrency < 1
        or not _positive(config.timeout_seconds)
        or not all(_positive(n) for n in declared if n is not None)
        or not all(_positive(n) for n in ceilings if n is not None)
        or any(n < config.timeout_seconds for n in ceilings if n is not None)
    ):
        raise ValueError("positive host limits required")


def call_limit(
    config: HostConfig, operation: Operation | None, principal: Actor | None = None
) -> float:
    """What the operation declares, up to the operator's ceiling; else the default.

    `principal` is given where a scope's own deadline bounds the call as well. The
    application's batch actor may then have as long as the operator allows a job."""
    limit = config.timeout_seconds
    if operation is not None and operation.timeout_seconds is not None:
        limit = min(operation.timeout_seconds, config.max_operation_seconds or limit)
    if principal is not None and principal.kind == "batch":
        return max(limit, config.max_job_seconds or limit)
    return limit


def job_limit(
    config: HostConfig, function: str, timeout_ms: int | None = None
) -> float:
    """How many seconds one run of `function` may take: the smaller of what the operation and
    the job (`timeout_ms`) declare. Without `max_job_seconds` that can only be less than an
    ordinary call's limit; with it, a longer declaration is refused and never shortened."""
    operation = next((op for op in config.operations if op.id == function), None)
    ordinary = call_limit(config, operation)
    declared = [
        seconds
        for seconds in (
            None if operation is None else operation.timeout_seconds,
            None if timeout_ms is None else timeout_ms / 1000,
        )
        if seconds is not None
    ]
    if not declared:
        return ordinary
    seconds, ceiling = min(declared), config.max_job_seconds
    if ceiling is None:
        return min(seconds, ordinary)
    if seconds > ceiling:
        raise ValueError(
            f"operation {function} declares {seconds:g} seconds as a job;"
            f" the operator allows {ceiling:g}"
        )
    return seconds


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
