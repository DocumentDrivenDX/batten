"""The execution a deployed host runs: the worker alone, or behind hooks and capabilities."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from batten.capabilities import HostCapabilities
from batten.capabilities.compose import LateGate
from batten.contracts import Execution, Observations
from batten.governed import Credentials
from batten.postgres import StoreFamily
from batten.storage import StorageProvider
from batten.umf_postgres.local.app_worker import AppWorkerPostgres

from ._capabilities import (
    DatabricksBindings,
    MessagingOperator,
    compose_capabilities,
)
from ._deployment import Deployment
from ._invited import LateHost, Served


def bind_staging(
    provider: object,
    stage_status: Callable[[str], Awaitable[str]] | None,
    operator: MessagingOperator | None,
) -> None:
    """Emitted messages need their stage grant and the operator's message bounds."""
    if isinstance(provider, AppWorkerPostgres):
        provider.stage_gate = stage_status
        if operator is not None:
            provider.message_limits = operator.limits


async def hosted_composition(
    deployment: Deployment,
    bindings: DatabricksBindings | None,
    credentials: Credentials,
    capture: Observations,
    provider: Execution,
    family: StoreFamily | None = None,
    served: Served | None = None,
) -> tuple[Execution, LateHost, HostCapabilities | None]:
    """The execution to give the host, the gate to bind to that host once it exists, and the
    capabilities. A deployment that declares neither hooks nor capabilities gets the provider
    itself and None."""
    gate = LateHost()
    if not deployment.composed:
        return provider, gate, None
    if bindings is None:
        raise ValueError("deployment declares hooks or capabilities; bindings required")
    built = await compose_capabilities(
        deployment, bindings, credentials, capture, provider, gate, family, served
    )
    bind_staging(
        provider, built.capabilities.permissions.stage_status, bindings.messaging
    )
    return built.execution, gate, built.capabilities


async def hosted_execution(
    deployment: Deployment,
    bindings: DatabricksBindings | None,
    credentials: Credentials,
    capture: Observations,
    provider: Execution,
    family: StoreFamily | None = None,
) -> tuple[Execution, LateGate]:
    """`hosted_composition` for a host that needs no capabilities outside its hooks."""
    execution, gate, _ = await hosted_composition(
        deployment, bindings, credentials, capture, provider, family
    )
    return execution, gate


@asynccontextmanager
async def storage_lifecycle(
    bindings: DatabricksBindings | None,
) -> AsyncGenerator[None, None]:
    """Prepare every bound storage provider before the host serves; close them after."""
    binding = None if bindings is None else bindings.storage
    providers = [] if binding is None else list(binding.resources.values())
    opened: list[StorageProvider] = []
    try:
        for provider in providers:
            await provider.prepare()
            opened.append(provider)
        yield
    finally:
        for provider in reversed(opened):
            await provider.aclose()
