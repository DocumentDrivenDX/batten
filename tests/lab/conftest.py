"""The operator's side of the lab: local providers and fakes of the outside world, built
from `capability-lab.operator.json`. Nothing here is application code."""

import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from _relay_fake import MemoryRelayBus
from batten.asgi import LocalIdentities
from batten.browser import Job, Limits, SourceBinding
from batten.capabilities import (
    BatchTablesBindingConfig,
    BrowserBindingConfig,
    EgressBinding,
    GovernedBindingConfig,
    GraphBindingConfig,
    HostCapabilities,
    InvocationContext,
    JobsBindingConfig,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    OntologyBindingConfig,
    PeopleBindingConfig,
    PlatformBindingConfig,
    RealtimeBindingConfig,
    SecretsBinding,
    ServicesBindingConfig,
    StorageBindingConfig,
    VectorBindingConfig,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.databricks.volumes import AppSource, VolumeJournal, create_provider
from batten.databricks.volumes.fake import FakeFilesApi
from batten.governed.sqlite import SqliteCatalog
from batten.graph.sqlite import SqliteGraphStore
from batten.hosting.local._people import LocalRoster
from batten.jobs import StoreBackend
from batten.jobs.sqlite import SqliteStore
from batten.messaging.codecs import JsonUtf8Codec
from batten.messaging.sqlite import SqliteMessageStore
from batten.model import AliasBinding, Budget, Reply, Spend
from batten.network.egress import Caps, RawResponse
from batten.notify import ChannelBinding, SendLedger, Template
from batten.notify import Limits as NotifyLimits
from batten.notify.memory import MemoryDirectory, MemorySendLedger, Outbox
from batten.ontology.arras import ArrasBackend
from batten.ontology.arras_http import ArrasHttpBackend, parse_arras_binding
from batten.platform import (
    Approval,
    Context,
    DeploymentService,
    parse_manifest,
    parse_release,
)
from batten.platform.local import LocalFilesProvider
from batten.platform.sqlite import SqliteLedger
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily
from batten.postgres.notify import PostgresSendLedger
from batten.postgres.services import PostgresBindingStore
from batten.postgres.vector import PostgresVectorStore
from batten.realtime import AudienceAccess, Broker
from batten.services import parse_catalog
from batten.services.sqlite import SqliteBindingStore
from batten.storage import Limits as StorageLimits
from batten.storage import StorageProvider
from batten.storage.local import create_store, initialize
from batten.vector.sqlite import SqliteVectorStore
from lab_directory import directory_binding
from lab_executables import executables_binding
from lab_invitations import invitations_binding
from pgrelay import PgRelayBus
from pgsupport import SCHEMA
from platform_databricks import platform as databricks_platform
from stub_arras import StubArras

LAB = Path(__file__).resolve().parents[2] / "examples/capability-lab"
SETTINGS = json.loads((LAB / "capability-lab.settings.json").read_text())["settings"]
OPERATOR = json.loads((LAB / "capability-lab.operator.json").read_text())


def clock() -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC)


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status))


class Source:
    async def read(self, key):
        return OPERATOR["secrets"].get(key)


class Transport:
    """A fake of the outside world: every request succeeds and is recorded."""

    def __init__(self):
        self.calls = []

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return RawResponse(200, {}, b"ok")


class Model:
    async def complete(self, request):
        return Reply("{}", 3, 2)


class Sandbox:
    """Stands in for a browser provider; no real provider exists yet."""

    def __init__(self):
        self.jobs = []

    async def render(self, job: Job) -> bytes:
        self.jobs.append(job)
        return b"\x89PNG\r\n\x1a\n" + b"x" * 20

    async def kill(self, job_id: str) -> None:
        return None


class Tokens:
    async def credential(self, actor):
        return {"sam": "tok-sam"}.get(actor.subject)


class BatchPort:
    """Stands in for a table provider opened with the lab's batch commands."""

    operations = frozenset({"put_reader", "list_readers"})

    async def execute(self, operation, inputs, *, key, mutation, cursor=None):
        return {"table": {"rows": [], "cursor": None}}


class Column:
    def __init__(self, name):
        self.name = name


class Position:
    value = "pos-1"


class Freshness:
    backend, as_of, consistency = "memory", Position(), "latest"


class Answer:
    columns = (Column("id"), Column("total"))
    rows = ({"id": "o1", "total": "10.00"},)
    truncated = False
    freshness = Freshness()


class Result:
    action, created, updated, deleted, linked, unlinked = "place-order", 1, 0, 0, 0, 0
    token, replayed = "tok-1", False


class Session:
    """A fake Arras session that answers and records."""

    def __init__(self):
        self.seen = []

    def query(self, module, sql, params, *, limit, consistency):
        self.seen.append(("query", module))
        return Answer()

    def invoke(self, action, inputs, *, idempotency_key):
        self.seen.append(("invoke", action, idempotency_key))
        return Result()


async def platform(tmp_path: Path, host: str = "local") -> PlatformBindingConfig:
    """Deploy the lab's managed package with the local files provider (or, for `databricks`,
    the bundle provider over a fake workspace), then bind the receipt."""
    if host == "databricks":
        return await databricks_platform(
            {
                **OPERATOR["platform_databricks"],
                "release": OPERATOR["platform"]["release"],
            },
            tmp_path,
        )
    data = OPERATOR["platform"]
    files = {name: text.encode() for name, text in data["files"].items()}
    inventory = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}
    root = tmp_path / "env"
    (root / "shared/customers").mkdir(parents=True)
    release = parse_release(data["release"])
    releases = {release.ref.id: release}
    service = DeploymentService(
        LocalFilesProvider(root),
        SqliteLedger(tmp_path / "ledger.db"),
        b"k" * 32,
        "lab",
        data["externals"],
    )
    manifest = parse_manifest(SETTINGS["platform_assets"])
    plan = await service.plan(manifest, inventory, releases)
    receipt = await service.apply(
        manifest,
        inventory,
        files,
        Approval(plan.hash, "ops"),
        "lab-1",
        Context("ana", "ops", True),
        releases,
    )
    return PlatformBindingConfig(service, receipt, inventory, releases)


@pytest.fixture
def platform_host(request: pytest.FixtureRequest) -> str:
    """`local` or `databricks`: the provider the lab's platform assets run on."""
    return str(getattr(request, "param", "local"))


def settings_for(host: str) -> dict:
    """The lab's settings; on `databricks` only the platform manifest differs."""
    if host == "local":
        return SETTINGS
    return {**SETTINGS, "platform_assets": OPERATOR["platform_databricks"]["manifest"]}


@pytest.fixture
def realtime_relay(request: pytest.FixtureRequest) -> str:
    """`none` (one process) or `memory-bus` (the broker is one of several on a shared bus)."""
    return str(getattr(request, "param", "none"))


@pytest.fixture
async def bus(
    request: pytest.FixtureRequest, realtime_relay: str
) -> AsyncIterator[MemoryRelayBus | PgRelayBus | None]:
    """The shared bus for `memory-bus`, or one PostgreSQL database for `postgres-bus`."""
    if realtime_relay == "postgres-bus":
        shared = PgRelayBus(request.getfixturevalue("store_database"), clock, True)
        yield shared
        await shared.aclose()
    else:
        yield MemoryRelayBus(clock) if realtime_relay == "memory-bus" else None


@pytest.fixture
def send_ledger_kind(request: pytest.FixtureRequest) -> str:
    """`memory` or `postgres`: the send ledger behind the lab's notification channel."""
    return str(getattr(request, "param", "memory"))


@pytest.fixture
def ontology_kind(request: pytest.FixtureRequest) -> str:
    """`session` (in-process Arras) or `http` (an Arras host over the egress transport)."""
    return str(getattr(request, "param", "session"))


def ontology_binding(kind: str, session: "Session") -> OntologyBindingConfig:
    if kind == "session":
        return OntologyBindingConfig(ArrasBackend(lambda actor: session))
    http = OPERATOR["ontology"]["http"]
    arras = StubArras(
        {http["token"]: "sam"},
        {"sam": {"shop"}},
        {"sam": {"shop/place_order"}},
    )
    return OntologyBindingConfig(
        ArrasHttpBackend(parse_arras_binding(http["settings"]), Tokens(), arras)
    )


@pytest.fixture
async def send_ledger(
    request: pytest.FixtureRequest, send_ledger_kind: str
) -> AsyncIterator[SendLedger]:
    if send_ledger_kind == "memory":
        yield MemorySendLedger(clock)
        return
    source = ConnectionSource(
        SourceSettings(request.getfixturevalue("store_database"), SCHEMA, max_size=4)
    )
    yield PostgresSendLedger(source, "lab.app", clock=clock)
    await source.aclose()


# Every provider the lab's declared storage is run against; the declaration never changes.
STORAGE_KINDS = ["local", "volumes-fake"]


async def storage_provider(kind: str, tmp_path: Path) -> StorageProvider:
    """A storage provider for one kind, built from the operator's limits and not yet prepared."""
    limits = StorageLimits(**OPERATOR["storage"]["limits"])
    if kind == "local":
        await initialize(tmp_path / "objects")
        return create_store(tmp_path / "objects", limits)
    if kind == "volumes-fake":
        # Built exactly as the Databricks host builds it, on the fake Files API. The three
        # conditional-write features are assumed here; only a workspace run can claim them.
        return create_provider(
            AppSource(FakeFilesApi()),
            "/Volumes/fabricated/lab/objects/lab",
            limits,
            journal=VolumeJournal("/Volumes/fabricated/lab/objects/lab"),
            assume_features=frozenset({
                "create_only",
                "conditional_replace",
                "conditional_delete",
            }),
        )
    raise ValueError(kind)


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)]
)
def stores(request: pytest.FixtureRequest) -> StoreFamily | None:
    """The PostgreSQL store family the lab's stateful stores run on, or None for SQLite."""
    if request.param == "sqlite":
        return None
    family: StoreFamily = request.getfixturevalue("store_family")
    return family


@pytest.fixture(params=STORAGE_KINDS)
async def bindings(
    request,
    tmp_path: Path,
    bus: MemoryRelayBus | PgRelayBus | None,
    stores: StoreFamily | None,
    send_ledger: SendLedger,
    platform_host: str,
    ontology_kind: str,
):
    """Every provider the lab needs, keyed by `HostCapabilities` argument."""
    provider = await storage_provider(request.param, tmp_path)
    await provider.prepare()
    try:
        yield await bindings_for(
            tmp_path, provider, bus, stores, send_ledger, platform_host, ontology_kind
        )
    finally:
        await provider.aclose()


async def bindings_for(
    tmp_path: Path,
    provider: StorageProvider,
    bus: MemoryRelayBus | PgRelayBus | None = None,
    family: StoreFamily | None = None,
    send_ledger: SendLedger | None = None,
    platform_host: str = "local",
    ontology_kind: str = "session",
) -> dict[str, object]:
    notify, gov = OPERATOR["notify"], OPERATOR["governed"]
    svc, brw, mdl = OPERATOR["services"], OPERATOR["browser"], OPERATOR["model"]
    templates = {
        k: Template(v["subject"], v["body"]) for k, v in notify["templates"].items()
    }
    session = Session()
    catalog = SqliteCatalog(tmp_path / "catalog.db", gov["grants"])
    catalog.create_table(gov["table"], gov["columns"])
    alias = AliasBinding(mdl["model"], Model(), Budget(mdl["tokens"], 3600))
    sam = {"sam": {"profile": {}, "operations": []}}
    roster = LocalIdentities(sam, max_sessions=1, ttl_seconds=60)
    return {
        "people": PeopleBindingConfig(LocalRoster(roster, None)),
        "secrets": SecretsBinding(
            {name: name for name in OPERATOR["secrets"]}, Source()
        ),
        "egress": EgressBinding(
            Transport(),
            Caps(
                approved_hosts=frozenset({"api.crm.example.com", "feed.example.com"}),
                secret_hosts={"crm-api": frozenset({"api.crm.example.com"})},
            ),
        ),
        "ontology": ontology_binding(ontology_kind, session),
        "jobs": JobsBindingConfig(StoreBackend(SqliteStore(tmp_path / "jobs.db"))),
        "notify": NotifyBindingConfig(
            {
                "mail": ChannelBinding(
                    Outbox(), templates, NotifyLimits(sends=100, per_recipient=2)
                )
            },
            MemoryDirectory({
                (who, "email"): address for who, address in notify["directory"].items()
            }),
            send_ledger or MemorySendLedger(clock),
        ),
        "graph": GraphBindingConfig(SqliteGraphStore(tmp_path / "graph.db")),
        "realtime": RealtimeBindingConfig(
            Broker(
                AudienceAccess({"invoices": "everyone"}, lambda subject: True),
                relay=None if bus is None else bus.instance(),
            )
        ),
        "governed": GovernedBindingConfig(catalog, Tokens()),
        "model": ModelBindingConfig(
            {"summarize": alias, "extract": alias}, Spend(clock)
        ),
        "vector": VectorBindingConfig(
            SqliteVectorStore(tmp_path / "vectors.db")
            if family is None
            else PostgresVectorStore(family.source, family.scope)
        ),
        "messaging": MessagingBindingConfig(
            SqliteMessageStore(tmp_path / "messages.db", clock),
            {"review-json-v1": JsonUtf8Codec()},
            frozenset(OPERATOR["messaging"]["reasons"]),
        ),
        "batch_tables": BatchTablesBindingConfig(BatchPort()),
        "directory": directory_binding(),
        "invitations": invitations_binding(),
        "executables": executables_binding(),
        "storage": StorageBindingConfig({OPERATOR["storage"]["resource"]: provider}),
        "platform": await platform(tmp_path, platform_host),
        "services": ServicesBindingConfig(
            parse_catalog(svc["catalog"]),
            SqliteBindingStore(tmp_path / "bindings.db")
            if family is None
            else PostgresBindingStore(family.source, family.scope),
            svc["deployment"],
            set(svc["admitted"]).__contains__,
            lambda who, export: who in svc["granted"],
        ),
        "browser": BrowserBindingConfig({
            "brand": SourceBinding(
                Sandbox(),
                sandbox=brw["sandbox"],
                profile=brw["profile"],
                proxy=brw["proxy"],
                hosts=tuple(brw["hosts"]),
                approved_by=brw["approved_by"],
                limits=Limits(refusal_floor_ms=0),
            )
        }),
    }


@dataclass
class Lab:
    """The whole lab, admitted, as one person's invocation sees it."""

    context: InvocationContext
    capture: Capture
    transport: Transport
    outbox: Outbox
    broker: Broker
    bus: MemoryRelayBus | PgRelayBus | None
    services: ServicesBindingConfig


@pytest.fixture
async def lab(
    bindings, bus: MemoryRelayBus | PgRelayBus | None, platform_host: str
) -> Lab:
    capture = Capture()
    caps = HostCapabilities(Gate(), capture, settings_for(platform_host), **bindings)
    scope = ExecutionScope(ArtifactRef("lab", "d"), Actor("sam"), "req-1", 10**9, "l")
    egress = cast(EgressBinding, bindings["egress"])
    notify = cast(NotifyBindingConfig, bindings["notify"])
    return Lab(
        caps.context(scope),
        capture,
        cast(Transport, egress.transport),
        cast(Outbox, notify.channels["mail"].backend),
        cast(RealtimeBindingConfig, bindings["realtime"]).broker,
        bus,
        cast(ServicesBindingConfig, bindings["services"]),
    )
