from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Container, Iterable, Mapping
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
from batten.permissions import (
    LOCAL_POLICY,
    Ledger,
    Policy,
    Store,
    fold_principal,
    principal_problem,
)
from batten.postgres import StoreFamily
from batten.postgres.messaging import PostgresMessageStore
from batten.postgres.model import PostgresSpend
from batten.postgres.notify import PostgresSendLedger
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.postgres.realtime import PostgresRealtimeRelay
from batten.postgres.services import PostgresBindingStore
from batten.postgres.vector import PostgresVectorStore
from batten.realtime import AudienceAccess, Broker
from batten.tables import TablePort
from batten.vector import Limits as VectorLimits

from ._agent_operator import AgentOperator
from ._browser import BrowserOperator, bound_hosts, browser_binding, check_browser
from ._deployment import Deployment
from ._egress import PersonExchange, with_person
from ._invited import Served, invitations_binding
from ._notify import notify_binding
from ._people import PinnedRoster
from ._platform import PlatformOperator, platform_binding
from ._services import ServicesBinding
from ._stage import batch_tables
from ._stores_binding import check_stores, check_transfers

REQUESTED_BY = "databricks-host"
_LOG = logging.getLogger("batten.hosting.databricks")


class NoCredentials:
    async def credential(self, actor: Actor) -> str | None:
        return None


@dataclass(frozen=True)
class MessagingOperator:
    codecs: Mapping[str, PayloadCodec]
    reason_codes: frozenset[str]
    limits: MessagingLimits = MessagingLimits()


@dataclass(frozen=True)
class DatabricksBindings:
    ledger: Store | None = None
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


def normalised(authors: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(a for a in (item.strip() for item in authors) if a))


def checked_authors(authors: Iterable[str], source: str) -> tuple[str, ...]:
    found: list[str] = []
    for item in authors:
        entry = item.strip()
        if not entry:
            continue
        problem = principal_problem(entry)
        if problem is not None:
            raise ValueError(
                f"{source}: the author entry {entry!r} {problem};"
                " write each author as user:<address>"
            )
        found.append(entry)
    return tuple(dict.fromkeys(found))


def identities(authors: Iterable[str]) -> frozenset[str]:
    return frozenset(normalised(authors))


def effective_bindings(
    deployment: Deployment,
    bindings: DatabricksBindings | None,
    authors: tuple[str, ...] = (),
) -> DatabricksBindings | None:
    given_authors = checked_authors(authors, "BATTEN_MANIFEST_AUTHORS")
    if bindings is not None:
        checked_authors(bindings.authors, "the authors in the bindings")
    plan = deployment.stores
    if (
        bindings is None
        and deployment.composed
        and not deployment.hooks
        and plan is not None
        and "permissions" in plan.components
    ):
        return DatabricksBindings(authors=given_authors)
    if bindings is None:
        return bindings
    own, given = normalised(bindings.authors), given_authors
    if not given:
        return bindings
    if own:
        if {fold_principal(a) for a in own} == {fold_principal(a) for a in given}:
            return bindings
        raise ValueError(
            f"BATTEN_MANIFEST_AUTHORS ({', '.join(given)}) differs from the"
            f" authors in the bindings ({', '.join(own)});"
            " set the authors in one place"
        )
    built = replace(bindings, authors=given)
    object.__setattr__(built, "host_ledger", bindings.host_ledger)
    object.__setattr__(built, "host_realtime", bindings.host_realtime)
    return built


def with_ledger(
    bindings: DatabricksBindings | None,
    family: StoreFamily | None,
    keys: LedgerKeys | None,
) -> DatabricksBindings | None:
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
    people: Container[str],
) -> DatabricksBindings | None:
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
    access = AudienceAccess(plan.audiences, people.__contains__)
    built = replace(
        bindings, realtime=RealtimeBindingConfig(Broker(access, relay=relay))
    )
    object.__setattr__(built, "host_ledger", bindings.host_ledger)
    object.__setattr__(built, "host_realtime", True)
    return built


async def notifications(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> NotifyBindingConfig | None:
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
    if bindings is not None:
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
    served: Served | None = None,
) -> Composition:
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
        permission_drafts(settings, bound_hosts(bindings.browser)),
        requested_by=REQUESTED_BY,
        authors=normalised(bindings.authors),
    )
    configured = {fold_principal(a) for a in normalised(bindings.authors)}
    for listed in await ledger.listing(application):
        recorded = {fold_principal(a) for a in listed.request.authors} - {
            fold_principal(REQUESTED_BY)
        }
        if listed.request.revision == revision and recorded != configured:
            _LOG.warning(
                "the %d configured authors do not apply to this revision, whose"
                " requests were recorded with %d; a new release revision is"
                " needed for them to take effect",
                len(configured),
                len(recorded),
            )
            break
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
            people=PeopleBindingConfig(PinnedRoster(deployment, served)),
            graph=bindings.graph,
            vector=_vector(deployment, bindings, family),
            services=_services(deployment, bindings, family),
            messaging=await _messaging(deployment, bindings, family),
            platform=await _platform(deployment, bindings, family),
            browser=await _browser(deployment, bindings, capture),
            permissions=PermissionBindingConfig(ledger, application, revision, grants),
            invitations=invitations_binding(
                deployment.invitations,
                application,
                family,
                gate,
                served,
            ),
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
    if family is None or not _component(deployment, "vector", family):
        return None
    store = PostgresVectorStore(family.source, family.scope)
    return VectorBindingConfig(store, bindings.vector_limits)


def _services(
    deployment: Deployment, bindings: DatabricksBindings, family: StoreFamily | None
) -> ServicesBindingConfig | None:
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
