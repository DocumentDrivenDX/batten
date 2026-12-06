"""Build `HostCapabilities` on a deployed Databricks host, with the permission ledger as the gate.

What the host admits (see SD-002): hooks the operator supplies, named in the descriptor by
operation, never loaded from the release; and declared settings for secrets, connections
(egress), ontology, governed data, the AI model, jobs and schedules. What stays refused: any
other declared capability, hook code that comes from the release, a ledger that is not
durable, and the local default-allow policy. Every risky request goes through the ledger
(CONTRACT-027): the host submits what the manifest asks for, reads the grants, refuses
admission while a required one is not approved, and checks the ledger on every call."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from batten.capabilities import (
    EgressBinding,
    GovernedBindingConfig,
    Hook,
    JobsBindingConfig,
    ModelBindingConfig,
    OntologyBindingConfig,
    PermissionBindingConfig,
    RealtimeBindingConfig,
    SecretsBinding,
    StorageBindingConfig,
    permission_drafts,
)
from batten.capabilities.compose import (
    CapabilityBindings,
    Composition,
    LateGate,
    compose,
)
from batten.contracts import Actor, Execution, Observations
from batten.governed import Credentials, Executor
from batten.jobs.databricks import DatabricksJobs, JsonFactories
from batten.network.egress.address import PUBLIC_ONLY
from batten.permissions import LOCAL_POLICY, Ledger, Policy, Store
from batten.storage import StorageProvider

from ._deployment import Deployment

REQUESTED_BY = "databricks-host"


class NoCredentials:
    """For work with nobody signed in, such as a Databricks job: governed data is refused."""

    async def credential(self, actor: Actor) -> str | None:
        return None


@dataclass(frozen=True)
class DatabricksBindings:
    """What the operator supplies to a deployed host, in code the operator runs.

    `ledger` must be durable: the store says so with `durable = True`. None of the stores in
    this repository does yet (SQLite and memory are refused), so a host that needs
    capabilities cannot start until a PostgreSQL store exists (SD-002, second gap).

    `realtime` is a broker with no relay: it reaches only the viewers on its own process, so a
    deployment that declares realtime must run one instance (`compute_max_instances = 1`);
    the app cannot read the instance count, so that stays the operator's assertion.

    `egress` should come from `egress_binding()` in `_egress.py`; `check_bindings` refuses a
    transport that does not report the public-address policy (`address_policy`)."""

    ledger: Store
    policy: Policy = field(default_factory=Policy)
    hooks: Mapping[str, Hook] = field(default_factory=dict)
    secrets: SecretsBinding | None = None
    egress: EgressBinding | None = None
    ontology: OntologyBindingConfig | None = None
    model: ModelBindingConfig | None = None
    governed: Executor | None = None
    realtime: RealtimeBindingConfig | None = None
    jobs_api: object | None = None
    jobs_task: Callable[[str, str], dict[str, object]] | None = None
    storage: StorageBindingConfig | None = None


def check_bindings(deployment: Deployment, bindings: DatabricksBindings | None) -> None:
    """Refuse early, before the app serves, anything that would leave a gate open."""
    if not deployment.composed:
        return
    if bindings is None:
        raise ValueError(
            "deployment declares hooks or capabilities; operator bindings required"
        )
    if getattr(bindings.ledger, "durable", False) is not True:
        raise ValueError("a durable permission ledger is required")
    if bindings.policy == LOCAL_POLICY:
        raise ValueError("local default-allow policy refused on a deployed host")
    if (
        bindings.egress is not None
        and getattr(bindings.egress.transport, "address_policy", None)
        is not PUBLIC_ONLY
    ):
        raise ValueError("egress transport must apply the public-address policy")
    if set(bindings.hooks) != set(deployment.hooks):
        raise ValueError("operator hooks differ from the hooks the release declares")


async def compose_capabilities(
    deployment: Deployment,
    bindings: DatabricksBindings,
    credentials: Credentials,
    capture: Observations,
    execution: Execution,
    gate: LateGate,
) -> Composition:
    """Submit the manifest's requests, read the grants, and build capabilities behind them.

    Raises a permission error (`permission_pending`, `permission_denied`, ...) while a required
    permission is not approved. `gate` is bound to the host by the caller once it exists."""
    check_bindings(deployment, bindings)
    ledger = Ledger(bindings.ledger, bindings.policy)
    application, revision = deployment.artifact.id, deployment.artifact.digest
    settings = deployment.settings
    await ledger.submit(
        application,
        revision,
        hashlib.sha256(revision.encode()).hexdigest(),
        permission_drafts(settings),
        requested_by=REQUESTED_BY,
    )
    grants = await ledger.grants(application, revision)
    return compose(
        gate,
        capture,
        settings,
        CapabilityBindings(
            secrets=bindings.secrets,
            egress=bindings.egress,
            ontology=bindings.ontology,
            model=bindings.model,
            realtime=bindings.realtime,
            governed=None
            if bindings.governed is None
            else GovernedBindingConfig(bindings.governed, credentials),
            jobs=_jobs(deployment, bindings),
            storage=bindings.storage,
            permissions=PermissionBindingConfig(ledger, application, revision, grants),
        ),
        execution,
        bindings.hooks,
        deployment.operation_names,
    )


def _jobs(
    deployment: Deployment, bindings: DatabricksBindings
) -> JobsBindingConfig | None:
    plan = deployment.jobs
    if plan is None or bindings.jobs_api is None or bindings.jobs_task is None:
        return None
    backend = DatabricksJobs(
        bindings.jobs_api,
        JsonFactories(bindings.jobs_task),
        plan.prefix,
        plan.jobs,
        plan.schedules,
    )
    return JobsBindingConfig(backend)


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


async def hosted_execution(
    deployment: Deployment,
    bindings: DatabricksBindings | None,
    credentials: Credentials,
    capture: Observations,
    provider: Execution,
) -> tuple[Execution, LateGate]:
    """The execution to give the host, and the gate to bind to that host once it exists:
    the provider itself when the deployment declares neither hooks nor capabilities,
    otherwise the provider behind the composition."""
    gate = LateGate()
    if not deployment.composed:
        return provider, gate
    if bindings is None:
        raise ValueError("deployment declares hooks or capabilities; bindings required")
    built = await compose_capabilities(
        deployment, bindings, credentials, capture, provider, gate
    )
    return built.execution, gate
