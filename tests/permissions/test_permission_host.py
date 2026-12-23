from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.capabilities import (
    EgressBinding,
    HostCapabilities,
    JobsBindingConfig,
    PermissionBindingConfig,
    SecretsBinding,
    VectorBindingConfig,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.jobs import JobsError, StoreBackend
from batten.jobs.sqlite import SqliteStore
from batten.network.egress import Caps, EgressError, RawResponse
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from batten.permissions.sqlite import SqliteEventStore
from batten.secrets import SecretsError
from batten.vector import Item, VectorError, collection
from batten.vector.sqlite import SqliteVectorStore

SHA = "a" * 64
OPS = Approver("ops", frozenset({"operator"}))
OPS2 = Approver("ops2", frozenset({"operator", "secret-owner"}))
SETTINGS = {
    "secrets": [{"purpose": "crm-api", "description": "t"}],
    "connections": [
        {
            "id": "crm",
            "host": "api.example.com",
            "methods": ["GET", "POST"],
            "auth": {"secret": {"purpose": "crm-api"}},
        }
    ],
    "vector_search": {"collections": [{"id": "docs", "dimensions": 2}]},
}


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status))


class Source:
    async def read(self, key):
        return "fabricated-token"


class Transport:
    def __init__(self):
        self.calls = []

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return RawResponse(200, {}, b"ok")


def scope():
    return ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")


async def approve_all(ledger, requests, skip=()):
    for request in requests:
        if request.key in skip:
            continue
        version = 1
        await ledger.decide(
            request.id,
            "approve",
            OPS,
            decision_id=f"o-{request.id}",
            expected_version=version,
        )
        if request.risk == "credential":
            await ledger.decide(
                request.id,
                "approve",
                OPS2,
                decision_id=f"p-{request.id}",
                expected_version=2,
            )


async def host(tmp_path: Path, ledger, transport, **extra):
    grants = await ledger.grants("review-queue", "r1")
    binding = PermissionBindingConfig(ledger, "review-queue", "r1", grants)
    return HostCapabilities(
        Gate(),
        extra.get("capture", Capture()),
        SETTINGS,
        secrets=SecretsBinding({"crm-api": "k"}, Source()),
        egress=EgressBinding(transport, Caps()),
        vector=VectorBindingConfig(SqliteVectorStore(tmp_path / "v.db")),
        permissions=binding,
    )


async def test_nothing_runs_until_the_required_permissions_are_approved(tmp_path: Path):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    drafts = permission_drafts(SETTINGS)
    assert {d.key: (d.risk, d.required) for d in drafts} == {
        "egress/host/api.example.com": ("external", True),
        "secrets/send/crm-api@api.example.com": ("credential", True),
        "secrets/use/crm-api": ("credential", True),
        "vector/resource/docs": ("routine", True),
    }
    with pytest.raises(PermissionsError) as unsubmitted:
        await host(tmp_path, ledger, Transport())
    assert unsubmitted.value.code == "permission_pending"
    requests = await ledger.submit(
        "review-queue", "r1", SHA, drafts, requested_by="author"
    )
    with pytest.raises(PermissionsError):
        await host(tmp_path, ledger, Transport())
    await approve_all(ledger, requests, skip={"vector/resource/docs"})
    with pytest.raises(PermissionsError) as one_left:
        await host(tmp_path, ledger, Transport())
    assert one_left.value.detail == "vector/resource/docs"
    await approve_all(ledger, [r for r in requests if r.key == "vector/resource/docs"])
    transport = Transport()
    caps = await host(tmp_path, ledger, transport)
    context = caps.context(scope())
    assert (await context.egress().connection("crm").request("GET", "/x")).status == 200
    assert transport.calls[0]["host"] == "api.example.com"


def test_keyword_search_is_asked_for_and_leaves_other_requests_unchanged():
    def params(**extra: object) -> object:
        spec = {"id": "docs", "dimensions": 2, **extra}
        (draft,) = permission_drafts({"vector_search": {"collections": [spec]}})
        return draft.params

    assert params() == {"dimensions": 2, "metric": "cosine"}
    assert params(text=True) == {"dimensions": 2, "metric": "cosine", "text": True}


async def test_revocation_bites_the_next_call_even_with_everything_cached(
    tmp_path: Path,
):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    requests = await ledger.submit(
        "review-queue", "r1", SHA, permission_drafts(SETTINGS), requested_by="author"
    )
    await approve_all(ledger, requests)
    capture = Capture()
    caps = await host(tmp_path, ledger, Transport(), capture=capture)
    context = caps.context(scope())
    docs = collection(context, "docs")
    assert await docs.upsert([Item("a", [1.0, 0.0], readers=["*"])]) == 1
    vector_key = next(r for r in requests if r.key == "vector/resource/docs")
    grant = ledger._state.granted[vector_key.id]
    await ledger.revoke(grant, "audit finding", OPS)
    with pytest.raises(VectorError) as denied:
        await docs.query([1.0, 0.0], k=1)
    assert denied.value.code == "permission_denied"
    assert capture.frames[-1] == ("vector:query:docs", "permission_denied")


async def test_egress_comes_from_grants_and_narrowed_methods_are_enforced(
    tmp_path: Path,
):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    requests = await ledger.submit(
        "review-queue", "r1", SHA, permission_drafts(SETTINGS), requested_by="author"
    )
    for request in requests:
        if request.key == "egress/host/api.example.com":
            await ledger.decide(
                request.id,
                "approve",
                OPS,
                decision_id="h",
                expected_version=1,
                conditions={"methods": ["GET"]},
            )
    await approve_all(
        ledger, [r for r in requests if r.key != "egress/host/api.example.com"]
    )
    with pytest.raises(
        PermissionsError
    ) as wider:  # the manifest asks for POST; only GET was approved
        await host(tmp_path, ledger, Transport())
    assert wider.value.code == "permission_denied"


async def test_an_operator_binding_cannot_widen_what_was_approved(tmp_path: Path):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    requests = await ledger.submit(
        "review-queue", "r1", SHA, permission_drafts(SETTINGS), requested_by="author"
    )
    await approve_all(ledger, requests)
    grants = await ledger.grants("review-queue", "r1")
    generous = Caps(approved_hosts=frozenset({"evil.example.com"}))
    caps = HostCapabilities(
        Gate(),
        Capture(),
        SETTINGS,
        secrets=SecretsBinding({"crm-api": "k"}, Source()),
        egress=EgressBinding(Transport(), generous),
        vector=VectorBindingConfig(SqliteVectorStore(tmp_path / "v.db")),
        permissions=PermissionBindingConfig(ledger, "review-queue", "r1", grants),
    )
    assert (
        caps.context(scope()).egress().connection("crm")
    )  # api.example.com, from the grant
    evil = {
        **SETTINGS,
        "connections": [{"id": "crm", "host": "evil.example.com", "methods": ["GET"]}],
    }
    with pytest.raises(
        PermissionsError
    ):  # the evil host was never requested or approved
        HostCapabilities(
            Gate(),
            Capture(),
            evil,
            egress=EgressBinding(Transport(), generous),
            permissions=PermissionBindingConfig(ledger, "review-queue", "r1", grants),
        )


def test_hosts_without_a_ledger_behave_as_before():
    caps = HostCapabilities(Gate(), Capture(), {})
    assert caps.permissions.require({"x/y/z": True}) is None


def test_every_capability_turns_its_declarations_into_permissions():
    settings = {
        "model": {
            "aliases": [{"id": "summarize", "purpose": "p", "max_output_tokens": 500}]
        },
        "channels": [{"id": "ops-mail", "kind": "email", "templates": ["welcome"]}],
        "realtime": {"channels": [{"id": "updates", "payload": "note"}]},
        "jobs": [{"id": "nightly", "function": "reindex"}],
        "schedules": [
            {
                "id": "every",
                "function": "reindex",
                "when": "* * * * *",
                "timezone": "UTC",
            }
        ],
        "governed_data": {
            "sources": [
                {
                    "id": "orders",
                    "table": "main.sales.orders",
                    "access": "read",
                    "columns": ["id"],
                }
            ]
        },
        "graph_data": {
            "graph": "people",
            "node_types": {"person": {}},
            "edge_types": {"knows": {"source": ["person"], "target": ["person"]}},
        },
    }
    found = {d.key: d.risk for d in permission_drafts(settings)}
    assert found == {
        "model/alias/summarize": "data",
        "notify/channel/ops-mail": "external",
        "realtime/channel/updates": "routine",
        "jobs/run-as/reindex": "standing",
        "governed/table/orders": "data",
        "graph/resource/people": "routine",
        "graph/write/people": "data",
    }
    assert permission_drafts({}) == ()


async def _revoke(ledger, requests, key):
    request = next(r for r in requests if r.key == key)
    await ledger.revoke(ledger._state.granted[request.id], "audit finding", OPS)


async def _approved_host(tmp_path: Path, transport, capture=None):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    requests = await ledger.submit(
        "review-queue", "r1", SHA, permission_drafts(SETTINGS), requested_by="author"
    )
    await approve_all(ledger, requests)
    caps = await host(tmp_path, ledger, transport, capture=capture or Capture())
    return ledger, requests, caps


async def test_revoking_a_host_stops_the_next_request_without_reaching_the_wire(
    tmp_path: Path,
):
    transport = Transport()
    ledger, requests, caps = await _approved_host(tmp_path, transport)
    crm = caps.context(scope()).egress().connection("crm")
    assert (await crm.request("GET", "/x")).status == 200
    await _revoke(ledger, requests, "egress/host/api.example.com")
    with pytest.raises(EgressError) as denied:
        await crm.request("GET", "/x")
    assert denied.value.code == "permission_denied"
    assert len(transport.calls) == 1


async def test_revoking_the_secret_pairing_stops_requests_that_carry_it(
    tmp_path: Path,
):
    transport = Transport()
    ledger, requests, caps = await _approved_host(tmp_path, transport)
    crm = caps.context(scope()).egress().connection("crm")
    await _revoke(ledger, requests, "secrets/send/crm-api@api.example.com")
    with pytest.raises(EgressError) as denied:
        await crm.request("GET", "/x")
    assert denied.value.code == "permission_denied"
    assert transport.calls == []


async def test_revoking_secret_use_refuses_resolution(tmp_path: Path):
    ledger, requests, caps = await _approved_host(tmp_path, Transport())
    secrets = caps.context(scope()).secrets()
    assert (await secrets.resolve("crm-api")).reveal() == "fabricated-token"
    await _revoke(ledger, requests, "secrets/use/crm-api")
    with pytest.raises(SecretsError) as denied:
        await secrets.resolve("crm-api")
    assert denied.value.code == "permission_denied"


JOB_SETTINGS = {
    "jobs": [{"id": "sync", "function": "sync-all"}],
    "schedules": [
        {
            "id": "nightly",
            "function": "sync-all",
            "when": "0 2 * * *",
            "timezone": "UTC",
        }
    ],
}


async def test_jobs_follow_the_run_as_grant_for_starts_and_schedule_firings(
    tmp_path: Path,
):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    requests = await ledger.submit(
        "review-queue",
        "r1",
        SHA,
        permission_drafts(JOB_SETTINGS),
        requested_by="author",
    )
    standing = Approver("ops", frozenset({"operator", "standing-owner"}))
    for request in requests:
        await ledger.decide(
            request.id, "approve", standing, decision_id="j", expected_version=1
        )
    grants = await ledger.grants("review-queue", "r1")
    caps = HostCapabilities(
        Gate(),
        Capture(),
        JOB_SETTINGS,
        jobs=JobsBindingConfig(StoreBackend(SqliteStore(tmp_path / "j.db"))),
        permissions=PermissionBindingConfig(ledger, "review-queue", "r1", grants),
    )
    schedule = caps.schedule_specs[0]
    nightly = caps.context(scope()).jobs().schedule("nightly")
    assert await caps.permissions.job_access(schedule)
    await nightly.pause()
    await nightly.resume()
    await nightly.history()
    await _revoke(ledger, requests, "jobs/run-as/sync-all")
    assert not await caps.permissions.job_access(schedule)
    for call in (
        lambda: caps.context(scope()).jobs().job("sync").start({}, run_key="k"),
        nightly.pause,
        nightly.resume,
        nightly.history,
    ):
        with pytest.raises(JobsError) as denied:
            await call()
        assert denied.value.code == "permission_denied"


async def _colliding_jobs_host(root: Path):
    root.mkdir()
    settings = {
        "jobs": [{"id": "nightly", "function": "run-job"}],
        "schedules": [
            {
                "id": "nightly",
                "function": "run-schedule",
                "when": "0 2 * * *",
                "timezone": "UTC",
            }
        ],
    }
    ledger = Ledger(
        SqliteEventStore(root / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    requests = await ledger.submit(
        "review-queue", "r1", SHA, permission_drafts(settings), requested_by="author"
    )
    standing = Approver("ops", frozenset({"operator", "standing-owner"}))
    for request in requests:
        await ledger.decide(
            request.id,
            "approve",
            standing,
            decision_id=f"j-{request.id}",
            expected_version=1,
        )
    grants = await ledger.grants("review-queue", "r1")
    caps = HostCapabilities(
        Gate(),
        Capture(),
        settings,
        jobs=JobsBindingConfig(StoreBackend(SqliteStore(root / "j.db"))),
        permissions=PermissionBindingConfig(ledger, "review-queue", "r1", grants),
    )
    return ledger, requests, caps


async def test_jobs_and_schedules_with_the_same_id_follow_their_own_grants(
    tmp_path: Path,
):
    ledger, requests, caps = await _colliding_jobs_host(tmp_path / "job_revoked")
    await _revoke(ledger, requests, "jobs/run-as/run-job")
    with pytest.raises(JobsError) as denied:
        await caps.context(scope()).jobs().job("nightly").start({}, run_key="k1")
    assert denied.value.code == "permission_denied"
    nightly = caps.context(scope()).jobs().schedule("nightly")
    assert await caps.permissions.job_access(caps.schedule_specs[0])
    await nightly.pause()
    await nightly.resume()
    await nightly.history()

    ledger, requests, caps = await _colliding_jobs_host(tmp_path / "schedule_revoked")
    await _revoke(ledger, requests, "jobs/run-as/run-schedule")
    assert not await caps.permissions.job_access(caps.schedule_specs[0])
    nightly = caps.context(scope()).jobs().schedule("nightly")
    for call in (nightly.pause, nightly.resume, nightly.history):
        with pytest.raises(JobsError) as denied:
            await call()
        assert denied.value.code == "permission_denied"
    await caps.context(scope()).jobs().job("nightly").start({}, run_key="k2")
