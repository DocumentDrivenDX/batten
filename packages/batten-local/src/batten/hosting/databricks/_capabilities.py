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
from collections.abc import AsyncGenerator, Callable, Container, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

from batten.asgi import Transfers
from batten.capabilities import (
    BrowserBindingConfig,
    EgressBinding,
    GovernedBindingConfig,
    GraphBindingConfig,
    Hook,
    JobsBindingConfig,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    OntologyBindingConfig,
    PeopleBindingConfig,
    PermissionBindingConfig,
    PlatformBindingConfig,
    RealtimeBindingConfig,
    SecretsBinding,
    ServicesBindingConfig,
    StorageBindingConfig,
    VectorBindingConfig,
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
from batten.messaging import Limits as MessagingLimits
from batten.messaging import PayloadCodec
from batten.messaging import parse_requirements as parse_messaging
from batten.network.egress.address import PUBLIC_ONLY
from batten.permissions import LOCAL_POLICY, Ledger, Policy, Store
from batten.postgres import StoreFamily
from batten.postgres.messaging import PostgresMessageStore
from batten.postgres.model import PostgresSpend
from batten.postgres.notify import PostgresSendLedger
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.postgres.realtime import PostgresRealtimeRelay
from batten.postgres.services import PostgresBindingStore
from batten.postgres.vector import PostgresVectorStore
from batten.realtime import AudienceAccess, Broker
from batten.storage import StorageProvider
from batten.tables import TablePort
from batten.vector import Limits as VectorLimits

from ._agent_operator import AgentOperator
from ._browser import BrowserOperator, browser_binding, check_browser
from ._deployment import Deployment
from ._egress import PersonExchange, with_person
from ._notify import notify_binding
from ._people import PinnedRoster
from ._platform import PlatformOperator, platform_binding
from ._services import ServicesBinding
from ._stage import batch_tables
from ._stores_binding import check_stores, check_transfers

REQUESTED_BY = "databricks-host"


class NoCredentials:
    """For work with nobody signed in, such as a Databricks job: governed data is refused."""

    async def credential(self, actor: Actor) -> str | None:
        return None


@dataclass(frozen=True)
class MessagingOperator:
    """What the operator decides for messaging: a codec for each payload profile the release
    declares, the reason codes a consumer may give, and the bounds. The store is the host's:
    it is built in the stores schema when the stores binding lists `messaging`."""

    codecs: Mapping[str, PayloadCodec]
    reason_codes: frozenset[str]
    limits: MessagingLimits = MessagingLimits()


@dataclass(frozen=True)
class DatabricksBindings:
    """What the operator supplies to a deployed host, in code the operator runs.

    The permission ledger is durable, from one of two places and never both. When the host
    document declares the `batten.postgres.stores` binding with `permissions`, leave `ledger`
    None and the host builds `PostgresEventStore` in that schema (the production path). Without
    that component, `ledger` must be a store that says `durable = True`; SQLite and memory are
    refused.

    `authors` are the identities of whoever wrote or published the release. They are recorded
    on every request the host submits, so none of them can approve it (`approval_self`). A
    request id leaves authors out, so they must be set before the first real submit: a request
    already in the ledger keeps the authors it was stored with.

    Realtime has two sources, never both. When the stores binding lists `realtime` and gives
    `audiences`, the host builds the broker with the PostgreSQL relay, so viewers on every
    instance receive a message (up to five instances); leave `realtime` None. Otherwise
    `realtime` is an operator broker with no relay: it reaches only the viewers on its own
    process, so the deployment must run one instance (`compute_max_instances = 1`); the app
    cannot read the instance count, so that stays the operator's assertion.

    Notification channels come from the stores binding's `notify` setting: the host builds the
    channels with the PostgreSQL send ledger, the `secrets` source (credential names) and the
    `egress` transport, so both must be bound.

    `messaging` supplies codecs, reason codes and limits; the host builds the queue and topic
    store in the stores schema (the binding must list `messaging`), adds the declared
    resources and subscriptions, refuses to start when they differ from what is already
    provisioned, and runs the store's housekeeping once at start. A long-running host should
    call `PostgresMessageStore.maintain` on its own schedule too.

    `graph` binds declared graph data to a store; `_graph.py` builds the Truss one on the
    database the host already uses.

    `platform` (`_platform.py`) is the operator's workspace reads and binding for
    `platform_assets`; the stores binding must list `platform`, and the host reads the newest
    receipt from the ledger. The application never applies.

    `governed` is the SQL executor. One warehouse id is unchanged even when `settings`
    is listed. Several require `offered` and the stores component `settings`; the choice
    is not a grant.

    `browser` is the operator's Chromium binding (`_browser.py`): the pinned binary, the approved
    sources and, only when the Apps container cannot run the browser sandbox, the explicit
    `allow_nosandbox` approval. The child environment is scrubbed in every case.

    `transfers` is what hooks issue tokens from; it needs stores `transfers` and `storage`.

    `egress` should come from `egress_binding()` in `_egress.py`; `check_bindings` refuses a
    transport that does not report the public-address policy (`address_policy`).
    `person_exchange` lets a declared connection carry the signed-in person's own token.

    `agents` (`_agent_operator.py`) is needed when the release declares agents, with a `model` whose
    aliases agents can use (`_model_serving.serving_alias`) and an agent schema in the stores
    binding. Only a host that serves people runs agents; a job does not.

    `execution` is the application's own code (`LocalApplication.execution`), needed exactly
    when the bundle declares `operations`."""

    ledger: Store | None = None
    # the host built `ledger` from the stores binding
    host_ledger: bool = field(default=False, init=False)
    authors: tuple[str, ...] = ()
    policy: Policy = field(default_factory=Policy)
    hooks: Mapping[str, Hook] = field(default_factory=dict)
    secrets: SecretsBinding | None = None
    egress: EgressBinding | None = None
    person_exchange: PersonExchange | None = None
    ontology: OntologyBindingConfig | None = None
    model: ModelBindingConfig | None = None
    agents: AgentOperator | None = None
    governed: Executor | None = None
    realtime: RealtimeBindingConfig | None = None
    # the host built `realtime` from the stores binding
    host_realtime: bool = field(default=False, init=False)
    jobs_api: object | None = None
    jobs_task: Callable[[str, str], dict[str, object]] | None = None
    storage: StorageBindingConfig | None = None
    graph: GraphBindingConfig | None = None
    vector_limits: VectorLimits = field(default_factory=VectorLimits)
    services: ServicesBinding | None = None
    messaging: MessagingOperator | None = None
    platform: PlatformOperator | None = None
    browser: BrowserOperator | None = None
    transfers: Transfers | None = None
    execution: Callable[[TablePort, Mapping[str, str]], Execution] | None = None


def effective_bindings(
    deployment: Deployment,
    bindings: DatabricksBindings | None,
    authors: tuple[str, ...] = (),
) -> DatabricksBindings | None:
    """A release whose only operator input is the ledger can start without operator code:
    composed, no hooks, and a stores binding that lists `permissions`."""
    plan = deployment.stores
    if (
        bindings is None
        and deployment.composed
        and not deployment.hooks
        and plan is not None
        and "permissions" in plan.components
    ):
        return DatabricksBindings(authors=authors)
    return bindings


def with_ledger(
    bindings: DatabricksBindings | None,
    family: StoreFamily | None,
    keys: LedgerKeys | None,
) -> DatabricksBindings | None:
    """Give the bindings the family's ledger when the operator supplied none."""
    if bindings is None or bindings.ledger is not None or family is None:
        return bindings
    if keys is None:
        raise ValueError("BATTEN_LEDGER_KEY required")
    built = replace(bindings, ledger=PostgresEventStore(family.source, keys=keys))
    object.__setattr__(built, "host_ledger", True)
    return built


def with_realtime(
    bindings: DatabricksBindings | None,
    deployment: Deployment,
    family: StoreFamily | None,
    people: Container[str] | None = None,
) -> DatabricksBindings | None:
    """Give the bindings a broker that relays through the family when the stores binding
    declares audiences. `everyone` is the subjects in `people`, by default the roster: the
    host passes its view of the roster and of the people a group admitted."""
    plan = deployment.stores
    if (
        bindings is None
        or family is None
        or plan is None
        or bindings.realtime is not None
        or plan.audiences is None
        or "realtime" not in deployment.settings
    ):
        return bindings
    relay = PostgresRealtimeRelay(family.source, family.scope)
    known = deployment.identities if people is None else people
    access = AudienceAccess(plan.audiences, known.__contains__)
    built = replace(
        bindings, realtime=RealtimeBindingConfig(Broker(access, relay=relay))
    )
    object.__setattr__(built, "host_ledger", bindings.host_ledger)
    object.__setattr__(built, "host_realtime", True)
    return built


async def notifications(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> NotifyBindingConfig | None:
    """The notification binding for declared channels, over the family's send ledger."""
    plan = deployment.stores
    if "channels" not in deployment.settings:
        return None
    if family is None or plan is None or plan.notify is None:
        raise ValueError(
            "notification channels need the stores binding's notify setting"
        )
    if bindings.secrets is None or bindings.egress is None:
        raise ValueError("notification channels need the secrets and egress bindings")
    return await notify_binding(
        plan.notify,
        ledger=PostgresSendLedger(family.source, family.scope),
        secrets=bindings.secrets.source,
        transport=bindings.egress.transport,
        roster=deployment.identities,
    )


def one_broker(deployment: Deployment, bindings: DatabricksBindings) -> None:
    """Realtime comes from the operator or from the stores binding, never both."""
    plan = deployment.stores
    if (
        plan is not None
        and plan.audiences is not None
        and "realtime" in deployment.settings
        and bindings.realtime is not None
        and not bindings.host_realtime
    ):
        raise ValueError("two realtime brokers declared")


def check_bindings(deployment: Deployment, bindings: DatabricksBindings | None) -> None:
    """Refuse early, before the app serves, anything that would leave a gate open."""
    if bindings is not None:  # also for a release with no hooks or settings
        given, storage = bindings.transfers, bindings.storage
        check_transfers(given, storage, deployment.settings, deployment.stores)
    if deployment.composed:
        _composed(deployment, bindings)


def _composed(deployment: Deployment, bindings: DatabricksBindings | None) -> None:
    if bindings is None:
        raise ValueError(
            "deployment declares hooks or capabilities; operator bindings required"
        )
    plan = deployment.stores
    check_stores(deployment.settings, plan)
    declared = plan is not None and "permissions" in plan.components
    if bindings.ledger is None:
        if not declared:
            raise ValueError("a durable permission ledger is required")
    elif declared and not bindings.host_ledger:
        raise ValueError("two permission ledgers declared")
    elif getattr(bindings.ledger, "durable", False) is not True:
        raise ValueError("a durable permission ledger is required")
    one_broker(deployment, bindings)
    check_browser("browser" in deployment.settings, bindings.browser)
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
    family: StoreFamily | None = None,
) -> Composition:
    """Submit the manifest's requests, read the grants, and build capabilities behind them.

    Raises a permission error (`permission_pending`, `permission_denied`, ...) while a required
    permission is not approved. `gate` is bound to the host by the caller once it exists."""
    check_bindings(deployment, bindings)
    if bindings.ledger is None:
        raise ValueError("a durable permission ledger is required")
    ledger = Ledger(bindings.ledger, bindings.policy)
    application, revision = deployment.artifact.id, deployment.artifact.digest
    settings = deployment.settings
    await ledger.submit(
        application,
        revision,
        hashlib.sha256(revision.encode()).hexdigest(),
        permission_drafts(settings),
        requested_by=REQUESTED_BY,
        authors=bindings.authors,
    )
    grants = await ledger.grants(application, revision)
    return compose(
        gate,
        capture,
        settings,
        CapabilityBindings(
            secrets=bindings.secrets,
            egress=with_person(bindings.egress, bindings.person_exchange, credentials),
            ontology=bindings.ontology,
            model=model_binding(deployment, bindings, family),
            realtime=bindings.realtime,
            notify=await notifications(deployment, bindings, family),
            governed=None
            if bindings.governed is None
            else GovernedBindingConfig(bindings.governed, credentials),
            jobs=_jobs(deployment, bindings),
            batch_tables=batch_tables(execution),
            storage=bindings.storage,
            people=PeopleBindingConfig(PinnedRoster(deployment)),
            graph=bindings.graph,
            vector=_vector(deployment, bindings, family),
            services=_services(deployment, bindings, family),
            messaging=await _messaging(deployment, bindings, family),
            platform=await _platform(deployment, bindings, family),
            browser=await _browser(deployment, bindings, capture),
            permissions=PermissionBindingConfig(ledger, application, revision, grants),
        ),
        execution,
        bindings.hooks,
        deployment.operation_names,
    )


def _component(deployment: Deployment, name: str, family: StoreFamily | None) -> bool:
    plan = deployment.stores
    return family is not None and plan is not None and name in plan.components


def model_binding(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> ModelBindingConfig | None:
    """The operator's model binding, counting in the stores schema when the binding lists
    `model`: one budget for every instance, kept across restarts. Otherwise as given."""
    if (
        bindings.model is None
        or family is None
        or not _component(deployment, "model", family)
    ):
        return bindings.model
    return replace(bindings.model, spend=PostgresSpend(family.source, family.scope))


def _vector(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> VectorBindingConfig | None:
    """pgvector in the family's schema, when the release declares `vector_search` and the
    stores binding lists `vector`. Without the component the declaration is refused."""
    if family is None or not _component(deployment, "vector", family):
        return None
    store = PostgresVectorStore(family.source, family.scope)
    return VectorBindingConfig(store, bindings.vector_limits)


def _services(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> ServicesBindingConfig | None:
    """The operator's catalog with the PostgreSQL binding store. Both are needed: a missing
    one leaves the declaration refused at admission."""
    given = bindings.services
    if (
        family is None
        or given is None
        or not _component(deployment, "services", family)
    ):
        return None
    return ServicesBindingConfig(
        given.catalog,
        PostgresBindingStore(family.source, family.scope),
        given.deployment,
        given.admitted,
        given.grants,
    )


async def _messaging(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> MessagingBindingConfig | None:
    """The messaging binding, or None when the release declares none or the operator or the
    stores binding gives nothing to build it from (admission then refuses the release)."""
    if "messaging" not in deployment.settings:
        return None
    operator = bindings.messaging
    if operator is None or family is None:
        return None
    requirements = parse_messaging(deployment.settings["messaging"])
    store = PostgresMessageStore(family.source, family.scope)
    await store.provision(requirements)
    await store.prepare(requirements)
    await store.maintain(operator.limits)
    return MessagingBindingConfig(
        store, operator.codecs, operator.reason_codes, operator.limits
    )


async def _platform(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> PlatformBindingConfig | None:
    """The platform assets binding: the newest receipt the operator's apply wrote to the
    ledger. A release that declares platform assets starts only once one exists."""
    declared = deployment.settings.get("platform_assets")
    if declared is None or bindings.platform is None or family is None:
        return None
    return await platform_binding(declared, bindings.platform, family)


async def _browser(
    deployment: Deployment, bindings: DatabricksBindings, capture: Observations
) -> BrowserBindingConfig | None:
    if "browser" not in deployment.settings or bindings.browser is None:
        return None
    return await browser_binding(bindings.browser, capture)


def _jobs(
    deployment: Deployment, bindings: DatabricksBindings
) -> JobsBindingConfig | None:
    plan = deployment.jobs
    if plan is None or bindings.jobs_api is None or bindings.jobs_task is None:
        return None
    tasks = JsonFactories(bindings.jobs_task)
    backend = DatabricksJobs(
        bindings.jobs_api, tasks, plan.prefix, plan.jobs, plan.schedules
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
