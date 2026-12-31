from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from batten.capabilities import HostCapabilities
from batten.capabilities.compose import LateGate
from batten.contracts import Execution, Observations
from batten.governed import Credentials
from batten.postgres import StoreFamily
from batten.storage import StorageProvider

from ._capabilities import (
    DatabricksBindings,
    compose_capabilities,
)
from ._deployment import Deployment
from ._invited import LateHost, Served


async def hosted_composition(
    deployment: Deployment,
    bindings: DatabricksBindings | None,
    credentials: Credentials,
    capture: Observations,
    provider: Execution,
    family: StoreFamily | None = None,
    served: Served | None = None,
) -> tuple[Execution, LateHost, HostCapabilities | None]:
    gate = LateHost()
    if not deployment.composed:
        return provider, gate, None
    if bindings is None:
        raise ValueError("deployment declares hooks or capabilities; bindings required")
    built = await compose_capabilities(
        deployment, bindings, credentials, capture, provider, gate, family, served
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
    execution, gate, _ = await hosted_composition(
        deployment, bindings, credentials, capture, provider, family
    )
    return execution, gate


@asynccontextmanager
async def storage_lifecycle(
    bindings: DatabricksBindings | None,
) -> AsyncGenerator[None, None]:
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
