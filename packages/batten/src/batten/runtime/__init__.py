"""Generic local host lifecycle and dispatch, independent of native providers."""

from __future__ import annotations

import asyncio
import math
import re
import uuid
import weakref
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from types import TracebackType

from batten.contracts import (
    Actor,
    ArtifactRef,
    ExecutionScope,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
    SelectedCallSpec,
    SelectedExecution,
    Selection,
    ShutdownReport,
)
from batten.entitlements import EntitlementSource
from batten.runtime._audit import audit_call, outcome_code
from batten.runtime._entitled import bind_entitlements, entitlement_failure
from batten.runtime._limits import call_limit, check_limits, job_limit, scope_limits
from batten.runtime._presence import gate_failure, operations_by_id
from batten.runtime._scope_close import close_scope, release_when_ended
from batten.runtime._scoped import invoke_scoped
from batten.runtime._selected_session import (
    SelectedSession,
    open_selected_session,
    record_result,
)
from batten.runtime._selection import selection_failure, valid_selection
from batten.runtime._standing import still_admitted


class _MutationAuthorityRevoked(Exception):
    pass


class Host:
    def __init__(
        self,
        config: HostConfig,
        services: HostServices,
        entitlements: EntitlementSource | None = None,
    ):
        """`entitlements` is required when an operation declares a resource
        (CONTRACT-035)."""
        check_limits(config)
        operations = operations_by_id(config.operations, services.presence)
        if len(operations) != len(config.operations) or services.ownership not in {
            "owned",
            "borrowed",
        }:
            raise ValueError("ambiguous operations or ownership")
        self.config, self.services, self.operations = config, services, operations
        self.entitlements = bind_entitlements(entitlements, operations, self._resolve)
        self.state = "new"
        self.admitted = False
        self.active: dict[asyncio.Future[None], asyncio.Task[object]] = {}
        self._scopes: dict[str, ExecutionScope] = {}
        self._scope_calls: dict[
            str, dict[asyncio.Future[None], asyncio.Task[object]]
        ] = {}
        self._draining_scopes: set[str] = set()
        self._scope_resources: dict[str, SelectedSession] = {}
        self._released: weakref.WeakValueDictionary[str, ExecutionScope] = (
            weakref.WeakValueDictionary()
        )

    async def start(self) -> None:
        if self.state == "running":
            return
        if self.state != "new":
            raise RuntimeError("host cannot restart")
        self.state = "starting"
        try:
            await self.services.execution.prepare()
        except BaseException:
            await self.aclose()
            raise
        self.state = "running"

    async def admit(self, artifact: ArtifactRef) -> bool:
        self.admitted = self.state == "running" and artifact == self.config.artifact
        return self.admitted

    async def readiness(self) -> str:
        return self.state

    async def still_admitted(self, actor: Actor) -> bool:
        return await still_admitted(self.services.identity, actor)

    def _limit(self, operation: str | None, principal: Actor | None = None) -> float:
        return call_limit(self.config, self.operations.get(operation or ""), principal)

    async def open_scope(
        self,
        actor: Actor,
        request_id: str,
        *,
        deadline_monotonic: float | None = None,
        api_digest: str | None = None,
        consistency: str | None = None,
        operation: str | None = None,
    ) -> ExecutionScope:
        if self.state != "running" or not self.admitted:
            raise RuntimeError("host is not admitted")
        now = self.services.monotonic()
        deadline = now + self._limit(operation)
        if deadline_monotonic is not None:
            if not math.isfinite(deadline_monotonic):
                raise ValueError("invalid scope request")
            deadline = min(now + self._limit(operation, actor), deadline_monotonic)
        if not request_id or not math.isfinite(deadline) or deadline <= now:
            raise ValueError("invalid scope request")
        if len(self._scopes) >= self.config.max_concurrency:
            raise RuntimeError("scope limit exceeded")
        scope = ExecutionScope(
            self.config.artifact,
            actor,
            request_id,
            deadline,
            uuid.uuid4().hex,
            api_digest,
            consistency,
        )
        self._scopes[scope.lease_id] = scope
        self._scope_calls[scope.lease_id] = {}
        return scope

    def scope_active(self, scope: ExecutionScope) -> bool:
        """Check this host's issued lease; operation authority is checked at dispatch."""
        return (
            self.state == "running"
            and self.admitted
            and self._scopes.get(scope.lease_id) is scope
            and scope.lease_id not in self._draining_scopes
            and scope.application == self.config.artifact
            and math.isfinite(scope.deadline_monotonic)
            and scope.deadline_monotonic > self.services.monotonic()
        )

    @asynccontextmanager
    async def open_selected_session(
        self,
        scope: ExecutionScope,
        *,
        consistency: str,
        calls: tuple[SelectedCallSpec, ...] | None = None,
    ) -> AsyncGenerator[None]:
        async with open_selected_session(
            self,
            scope,
            consistency=consistency,
            calls=calls,
            resources=self._scope_resources,
            draining_scopes=self._draining_scopes,
            drain_scope=lambda: self._drain_scope(scope),
        ):
            yield

    async def _drain_scope(self, scope: ExecutionScope) -> bool:
        self._draining_scopes.add(scope.lease_id)
        calls = {
            finished: task
            for finished, task in self._scope_calls.get(scope.lease_id, {}).items()
            if task is not asyncio.current_task()
        }
        for task in set(calls.values()):
            task.cancel()
        if calls:
            _done, pending = await asyncio.wait(
                calls, timeout=self.config.timeout_seconds
            )
            return not pending
        return True

    async def close_scope(self, scope: ExecutionScope) -> ShutdownReport:
        """End a scope. Its slot is given back once its calls and selected session have
        ended, which after a `draining` report, or a cancelled close, is later."""
        return await close_scope(self, scope)

    async def _capture(
        self,
        actor: Actor,
        operation: str,
        invocation: str,
        status: str,
        mutation: bool,
        code: str | None = None,
    ) -> None:
        async with asyncio.timeout(self.config.timeout_seconds):
            with outcome_code(code):
                await self.services.observations.capture(
                    actor, operation, invocation, status, mutation
                )

    async def _run(
        self, call: OperationCall, invocation: str, selection: Selection | None
    ) -> OperationOutcome:
        op = self.operations[call.operation]
        try:
            await self._capture(call.actor, op.id, invocation, "started", op.mutation)
        except Exception:
            return OperationOutcome(
                "unavailable", invocation, {}, "capture_unavailable"
            )
        try:
            async with self.services.observations.scope(call.actor, op.id, invocation):
                await self._check_mutation_authority(call, op)
                if selection is None:
                    result = await self.services.execution.invoke(call)
                elif isinstance(self.services.execution, SelectedExecution):
                    result = await self.services.execution.invoke_selected(
                        call, selection
                    )
                else:
                    return OperationOutcome(
                        "invalid", invocation, {}, "unsupported_selection"
                    )
            failure = await self._post_failure(call)
            if failure is not None:
                result = OperationOutcome(
                    "uncertain" if op.mutation else failure[0],
                    invocation,
                    {},
                    failure[1],
                )
        except _MutationAuthorityRevoked:
            result = OperationOutcome("denied", invocation, {}, "authority_revoked")
        except asyncio.CancelledError:
            await self._capture(
                call.actor,
                op.id,
                invocation,
                "uncertain" if op.mutation else "cancelled",
                op.mutation,
            )
            raise
        except Exception:
            result = OperationOutcome(
                "uncertain" if op.mutation else "unavailable",
                invocation,
                {},
                "provider_unavailable",
            )
        try:
            await self._capture(
                call.actor, op.id, invocation, result.status, op.mutation, result.code
            )
        except Exception:
            return OperationOutcome(
                "uncertain" if op.mutation else "unavailable",
                invocation,
                {},
                "capture_unavailable",
            )
        return replace(result, invocation=invocation)

    async def _check_mutation_authority(
        self, call: OperationCall, op: Operation
    ) -> None:
        if op.mutation and not await self.services.identity.check(call.actor, op.id):
            raise _MutationAuthorityRevoked

    async def _post_failure(self, call: OperationCall) -> tuple[str, str] | None:
        if not await self.services.identity.check(call.actor, call.operation):
            return "denied", "authority_revoked"
        return self._scope_limits(call)[1]

    async def _refuse(
        self, call: OperationCall, invocation: str, status: str, code: str
    ) -> OperationOutcome:
        operation = self.operations.get(call.operation)
        name, mutation = (
            (operation.id, operation.mutation) if operation else ("unknown", False)
        )
        try:
            async with self.services.observations.scope(call.actor, name, invocation):
                pass  # a refused call has a span too
            await self._capture(call.actor, name, invocation, status, mutation, code)
        except Exception:
            return OperationOutcome(
                "unavailable", invocation, {}, "capture_unavailable"
            )
        return OperationOutcome(status, invocation, {}, code)

    async def _admission_failure(
        self, call: OperationCall, invocation: str
    ) -> tuple[str, str] | None:
        if (
            self.state != "running"
            or not self.admitted
            or call.operation not in self.operations
        ):
            return "denied", "not_admitted"
        operation = self.operations[call.operation]
        if refused := await gate_failure(self.services, operation, call):
            return refused
        if operation.resource is not None:
            # A full host says so before it reads anything. It is asked again below,
            # because other calls may start while this one reads.
            failure = self._full() or await entitlement_failure(
                self.entitlements,
                operation,
                call,
                self.services.observations.scope(call.actor, operation.id, invocation),
            )
            if failure is not None:
                # A scope that ended while the check read is what refused its reads.
                return self._scope_limits(call)[1] or failure
        if self.state != "running" or not self.admitted:
            return "denied", "not_admitted"
        return self._full()

    def _full(self) -> tuple[str, str] | None:
        if len(self.active) >= self.config.max_concurrency:
            return "unavailable", "limit_exceeded"
        return None

    def _scope_limits(
        self, call: OperationCall
    ) -> tuple[float, tuple[str, str] | None]:
        principal = call.scope.principal if call.scope else None
        return scope_limits(self, call, self._limit(call.operation, principal))

    async def _call_limits(
        self, call: OperationCall, selection: Selection | None, invocation: str
    ) -> tuple[float, tuple[str, str] | None]:
        failure = await self._admission_failure(call, invocation)
        timeout = self._limit(call.operation)
        if failure is None:
            timeout, failure = self._scope_limits(call)
        if failure is None and selection is not None:
            failure = selection_failure(
                self.operations[call.operation], self.services.execution, selection
            )
        return timeout, failure

    async def _resolve(self, call: OperationCall) -> OperationOutcome:
        """Read a record's id and parent as the caller, through the same gate and record as
        any call. Its outcome is not the caller's answer, so a selected request does not
        hold it: the refusal that follows says only `not_entitled`."""
        if call.scope is None:
            return await self.invoke_scoped(call)
        with audit_call(self.operations.get(call.operation), call.inputs):
            return await self._invoke(call, None)

    async def invoke(
        self, call: OperationCall, *, selection: Selection | None = None
    ) -> OperationOutcome:
        with audit_call(self.operations.get(call.operation), call.inputs):
            result = await self._invoke(call, selection)
            record_result(self, call, result)
            return result

    async def _invoke(
        self, call: OperationCall, selection: Selection | None
    ) -> OperationOutcome:
        invocation = call.key or uuid.uuid4().hex
        if selection is not None and not valid_selection(selection):
            return await self._refuse(call, invocation, "invalid", "invalid_selection")
        if call.key is not None and not re.fullmatch(r"[a-f0-9-]{32,36}", call.key):
            return await self._refuse(call, uuid.uuid4().hex, "invalid", "invalid_key")
        try:
            call = call.snapshot()
        except (ValueError, TypeError, UnicodeError):
            return await self._refuse(call, invocation, "invalid", "invalid_inputs")
        timeout, failure = self._scope_limits(call)
        deadline = self.services.monotonic() + timeout
        remaining = timeout
        if failure is None:
            try:
                async with asyncio.timeout(timeout):
                    timeout, failure = await self._call_limits(
                        call, selection, invocation
                    )
            except TimeoutError:
                failure = ("unavailable", "deadline_exceeded")
        if failure is None:
            remaining = deadline - self.services.monotonic()
            if not math.isfinite(remaining) or remaining <= 0:
                failure = ("unavailable", "deadline_exceeded")
            remaining = min(timeout, remaining)
        if failure is not None:
            return await self._refuse(call, invocation, *failure)
        return await self._dispatch(call, invocation, selection, remaining)

    async def invoke_scoped(self, call: OperationCall) -> OperationOutcome:
        """Invoke one ingress call in a scope opened for its actor (hooks need one)."""
        with audit_call(self.operations.get(call.operation), call.inputs):
            return await invoke_scoped(self, call, self._refuse)

    async def _dispatch(
        self,
        call: OperationCall,
        invocation: str,
        selection: Selection | None,
        timeout: float,
    ) -> OperationOutcome:
        task = asyncio.current_task()
        finished = asyncio.get_running_loop().create_future()
        if task is not None:
            self.active[finished] = task
            if call.scope is not None:
                self._scope_calls[call.scope.lease_id][finished] = task
        try:
            async with asyncio.timeout(timeout):
                return await self._run(call, invocation, selection)
        except TimeoutError:
            return OperationOutcome(
                "uncertain"
                if self.operations[call.operation].mutation
                else "unavailable",
                invocation,
                {},
                "timeout",
            )
        finally:
            self.active.pop(finished, None)
            if call.scope is not None:
                self._scope_calls.get(call.scope.lease_id, {}).pop(finished, None)
            finished.set_result(None)

    async def aclose(self) -> ShutdownReport:
        if self.state == "closed":
            return ShutdownReport("closed", (self.config.artifact.id,), ())
        self.state, self.admitted = "draining", False
        current = asyncio.current_task()
        invocations = self.active.copy()
        tasks = set(invocations.values()) - {current}
        for task in tasks:
            task.cancel()
        pending_invocations = {
            completion
            for completion, task in invocations.items()
            if task is not current
        }
        if pending_invocations:
            _done, pending = await asyncio.wait(
                pending_invocations, timeout=self.config.timeout_seconds
            )
            if pending:
                return ShutdownReport(
                    "draining", (self.config.artifact.id,), ("cleanup_pending",)
                )
        if any(task is current for task in invocations.values()):
            return ShutdownReport(
                "draining", (self.config.artifact.id,), ("cleanup_pending",)
            )
        for lease, resource in tuple(self._scope_resources.items()):
            if not await resource.close(self.config.timeout_seconds):
                if scope := self._scopes.get(lease):
                    release_when_ended(self, scope)
                return ShutdownReport(
                    "draining", (self.config.artifact.id,), ("cleanup_pending",)
                )
        self._scope_resources.clear()
        if self.services.ownership == "owned":
            await self.services.execution.aclose()
        self._scopes.clear()
        self._scope_calls.clear()
        self._draining_scopes.clear()
        self.state = "closed"
        return ShutdownReport("closed", (self.config.artifact.id,), ())

    async def __aenter__(self) -> Host:
        await self.start()
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if (await self.aclose()).state != "closed":
            raise RuntimeError("host cleanup pending")


def create_host(
    config: HostConfig,
    services: HostServices,
    entitlements: EntitlementSource | None = None,
) -> Host:
    return Host(config, services, entitlements)


__all__ = ["Host", "create_host", "job_limit"]
