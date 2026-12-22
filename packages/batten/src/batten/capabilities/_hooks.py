"""Application hooks: Python code that runs around an admitted operation with a context."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Protocol, runtime_checkable

from batten.browser import Browser
from batten.contracts import (
    Execution,
    ExecutionScope,
    OperationCall,
    OperationOutcome,
    RequestScopedSelectedExecution,
    SelectedExecution,
    Selection,
)
from batten.executables import ExecutablesContext
from batten.governed import Catalog
from batten.graph import Graph
from batten.jobs import Jobs
from batten.messaging import Messaging
from batten.model import Models
from batten.network.egress import Egress
from batten.notify import Notifications
from batten.ontology import Ontology
from batten.platform import Assets
from batten.realtime import Realtime
from batten.secrets import Secrets
from batten.services import Services
from batten.tables.batch import BatchTables
from batten.vector import Vectors

from ._directory import DirectoryContext
from ._invitations import InvitationsContext
from ._people import PeopleContext


class Context(
    DirectoryContext, InvitationsContext, PeopleContext, ExecutablesContext, Protocol
):
    """What a hook may use: secrets and outbound calls bound to the call's scope."""

    def secrets(self) -> Secrets: ...
    def egress(self) -> Egress: ...
    def ontology(self) -> Ontology: ...
    def catalog(self) -> Catalog: ...

    def messaging(self) -> Messaging: ...

    def assets(self) -> Assets: ...

    def browser(self) -> Browser: ...

    def services(self) -> Services: ...

    def models(self) -> Models: ...

    def vectors(self) -> Vectors: ...

    def graph(self) -> Graph: ...

    def realtime(self) -> Realtime: ...

    def jobs(self) -> Jobs: ...

    def notify(self) -> Notifications: ...

    def batch_tables(self) -> BatchTables: ...


@runtime_checkable
class _Closing(Protocol):
    """A context that holds resources for one hook run. Not part of what a hook may call."""

    async def aclose(self) -> None: ...


class ContextFactory(Protocol):
    def context(self, scope: ExecutionScope) -> Context: ...


class Proceed(Protocol):
    """Runs the wrapped execution: with the call's own inputs, or with inputs the hook
    worked out. The wrapped execution checks either exactly as it checks a caller's."""

    def __call__(
        self, inputs: Mapping[str, object] | None = None
    ) -> Awaitable[OperationOutcome]: ...


Hook = Callable[[OperationCall, Context, Proceed], Awaitable[OperationOutcome]]


def _proceeding(
    call: OperationCall, run: Callable[[OperationCall], Awaitable[OperationOutcome]]
) -> Proceed:
    async def proceed(inputs: Mapping[str, object] | None = None) -> OperationOutcome:
        if inputs is None:
            return await run(call)
        try:
            changed = replace(call, inputs=inputs).snapshot()
        except (TypeError, ValueError):
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        return await run(changed)

    return proceed


@runtime_checkable
class _SelectedInner(Execution, SelectedExecution, Protocol):
    pass


class HookedExecution:
    """Runs a hook for operations that have one; all others pass straight through.

    The hook receives the call, a context bound to the call's live scope, and `proceed`,
    which runs the wrapped execution. A hook may call `proceed` once, never, or after
    its own work, and may pass `proceed` inputs it worked out in place of the caller's
    (the same key, actor and phase). The host has already admitted the call, checked identity and opened
    audit before the hook runs, and still applies its timeout and failure handling.
    """

    def __init__(
        self,
        inner: Execution,
        hooks: Mapping[str, Hook],
        capabilities: ContextFactory,
    ) -> None:
        self._inner, self._hooks, self._capabilities = inner, dict(hooks), capabilities

    async def prepare(self) -> None:
        await self._inner.prepare()

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        return await self._run(call, _proceeding(call, self._inner.invoke))

    async def _run(self, call: OperationCall, proceed: Proceed) -> OperationOutcome:
        hook = self._hooks.get(call.operation)
        if hook is None:
            return await proceed()
        if call.scope is None:
            return OperationOutcome("denied", call.key or "", {}, "no_scope")
        context = self._capabilities.context(call.scope)
        try:
            return await hook(call, context, proceed)
        finally:
            if isinstance(context, _Closing):
                await context.aclose()


class HookedSelectedExecution(HookedExecution):
    def __init__(
        self,
        inner: _SelectedInner,
        hooks: Mapping[str, Hook],
        capabilities: ContextFactory,
    ) -> None:
        super().__init__(inner, hooks, capabilities)
        self._selected = inner

    async def invoke_selected(
        self, call: OperationCall, selection: Selection
    ) -> OperationOutcome:
        return await self._run(
            call,
            _proceeding(call, lambda c: self._selected.invoke_selected(c, selection)),
        )


class HookedRequestExecution(HookedSelectedExecution):
    """Forwards `open_request` and the capability pin. Prepared scopes stay refused."""

    def __init__(
        self,
        inner: RequestScopedSelectedExecution,
        hooks: Mapping[str, Hook],
        capabilities: ContextFactory,
    ) -> None:
        if not isinstance(inner, _SelectedInner):
            raise TypeError("hooks cannot forward this execution")
        super().__init__(inner, hooks, capabilities)
        self._request = inner

    def capabilities(self) -> Mapping[str, str]:
        return self._request.capabilities()

    def open_request(self, scope: ExecutionScope):
        return self._request.open_request(scope)


def with_hooks(
    inner: Execution,
    hooks: Mapping[str, Hook],
    capabilities: ContextFactory,
) -> Execution:
    """Wrap `inner`. A prepared request scope is still refused."""
    if hasattr(inner, "open_prepared_request"):
        raise TypeError("hooks do not support prepared request-scoped execution yet")
    if isinstance(inner, RequestScopedSelectedExecution):
        return HookedRequestExecution(inner, hooks, capabilities)
    if isinstance(inner, _SelectedInner):
        return HookedSelectedExecution(inner, hooks, capabilities)
    return HookedExecution(inner, hooks, capabilities)
