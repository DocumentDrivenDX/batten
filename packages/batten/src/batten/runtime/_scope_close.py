"""Close a scope, and give its slot back once what it runs has ended."""

from __future__ import annotations

import asyncio
import weakref
from typing import Protocol

from batten.contracts import ExecutionScope, HostConfig, ShutdownReport
from batten.runtime._selected_session import SelectedSession


class _ClosingHost(Protocol):
    config: HostConfig
    _scopes: dict[str, ExecutionScope]
    _scope_calls: dict[str, dict[asyncio.Future[None], asyncio.Task[object]]]
    _scope_resources: dict[str, SelectedSession]
    _draining_scopes: set[str]
    _released: weakref.WeakValueDictionary[str, ExecutionScope]

    async def _drain_scope(self, scope: ExecutionScope) -> bool: ...


async def close_scope(host: _ClosingHost, scope: ExecutionScope) -> ShutdownReport:
    if host._released.get(scope.lease_id) is scope:
        return ShutdownReport("closed", (), ())
    if host._scopes.get(scope.lease_id) is not scope:
        raise ValueError("scope is not issued by this host")
    try:
        if await host._drain_scope(scope):
            resource = host._scope_resources.get(scope.lease_id)
            if resource is None or await resource.close(host.config.timeout_seconds):
                return ShutdownReport("closed", (), ())
        return ShutdownReport(
            "draining", (host.config.artifact.id,), ("scope_cleanup_pending",)
        )
    finally:
        release_when_ended(host, scope)


def release_when_ended(host: _ClosingHost, scope: ExecutionScope) -> None:
    """Release a closing scope now, or when its calls and selected session are done."""
    if host._scopes.get(scope.lease_id) is not scope:
        return
    running: list[asyncio.Future[None]] = [*host._scope_calls[scope.lease_id]]
    resource = host._scope_resources.get(scope.lease_id)
    if resource is not None and resource.task and not resource.task.done():
        running.append(resource.task)
    if running:
        # Closing the event loop can drop this callback; a closed loop ends the host.
        running[0].add_done_callback(lambda _: release_when_ended(host, scope))
        return
    host._scope_resources.pop(scope.lease_id, None)
    host._scope_calls.pop(scope.lease_id)
    host._scopes.pop(scope.lease_id)
    host._draining_scopes.discard(scope.lease_id)
    host._released[scope.lease_id] = scope
