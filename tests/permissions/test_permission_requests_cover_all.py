"""Graph writes, ontology access and service use ask the ledger like everything else."""

from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from batten.capabilities import (
    GraphBindingConfig,
    HostCapabilities,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.capabilities._permissions import PermissionGuard
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.graph import ABSENT, GraphError, PutNode, graph
from batten.graph.sqlite import SqliteGraphStore
from batten.permissions import Approver, Ledger, LiveGrants, Policy
from batten.permissions.sqlite import SqliteEventStore

SHA = "a" * 64
OPS = Approver("ops", frozenset({"operator"}))
SETTINGS = {
    "graph_data": {"graph": "work", "node_types": {"person": {}}},
    "ontology": {"modules": ["orders"], "actions": ["close-order"]},
    "service_binding": {"consumer": "review-queue"},
}


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    async def capture(self, actor, operation, invocation, status, mutation):
        pass


class Live:
    """Stands in for the ledger's live grants: only the listed keys are approved."""

    def __init__(self, approved):
        self.approved = set(approved)
        self.asked = []

    async def allowed(self, key):
        self.asked.append(key)
        return key in self.approved


def test_each_new_request_has_a_key_and_a_risk_class():
    found = {d.key: d.risk for d in permission_drafts(SETTINGS)}
    assert found == {
        "graph/resource/work": "routine",
        "graph/write/work": "data",
        "ontology/read/orders": "data",
        "ontology/invoke/close-order": "data",
        "services/consumer/review-queue": "data",
    }


async def test_guard_maps_each_operation_to_its_own_key():
    keys = frozenset(d.key for d in permission_drafts(SETTINGS))
    live = Live({"graph/resource/work", "ontology/read/orders"})
    guard = PermissionGuard(
        cast(LiveGrants, live),
        keys,
        names={"graph": "work", "services": "review-queue"},
    )
    assert await guard.allowed("graph:get")
    assert await guard.allowed("graph:history")
    assert not await guard.allowed("graph:apply")
    assert await guard.allowed("ontology:read:orders")
    assert not await guard.allowed("ontology:invoke:close-order")
    assert not await guard.allowed("services:use:anything")
    assert live.asked[-3:] == [
        "ontology/read/orders",
        "ontology/invoke/close-order",
        "services/consumer/review-queue",
    ]


async def test_choosing_a_warehouse_asks_for_no_grant():
    live = Live(set())
    guard = PermissionGuard(cast(LiveGrants, live), frozenset())
    assert await guard.allowed("governed:choose:warehouse")
    assert await guard.allowed("governed:warehouses")
    assert await guard.allowed("governed:grants")
    assert not await guard.allowed("governed:read:warehouse")
    assert not await guard.allowed("governed:write:warehouse")
    assert live.asked == []
    named = PermissionGuard(
        cast(LiveGrants, Live({"governed/table/warehouse"})),
        frozenset({"governed/table/warehouse"}),
    )
    assert await named.allowed("governed:read:warehouse")
    assert await named.allowed("governed:choose:warehouse")
    assert not await named.allowed("governed:statement:warehouse")


async def test_an_undeclared_name_is_refused_not_passed_through():
    guard = PermissionGuard(cast(LiveGrants, Live(set())), frozenset(), names={})
    assert not await guard.allowed("graph:apply")
    assert not await guard.allowed("ontology:read:orders")
    assert not await guard.allowed("ontology:read")
    assert not await guard.allowed("services:use:x")


async def test_schedules_map_separately_from_jobs_and_follow_run_as_grants():
    keys = frozenset({"jobs/run-as/run-job", "jobs/run-as/run-schedule"})
    live = Live({"jobs/run-as/run-job", "jobs/run-as/run-schedule"})
    guard = PermissionGuard(
        cast(LiveGrants, live),
        keys,
        functions={"sync": "run-job", "nightly": "run-job"},
        schedules={"daily": "run-schedule", "nightly": "run-schedule"},
    )
    for op in (
        "schedules:pause:daily",
        "schedules:resume:daily",
        "schedules:read:daily",
        "schedules:fire:daily",
    ):
        assert await guard.allowed(op)
    assert live.asked[-4:] == ["jobs/run-as/run-schedule"] * 4
    assert guard._key("jobs:start:nightly") == "jobs/run-as/run-job"
    assert guard._key("schedules:pause:nightly") == "jobs/run-as/run-schedule"
    assert guard._key("jobs:start:daily") is None
    assert guard._key("schedules:pause:sync") is None
    for refused in (
        "jobs:start:daily",
        "schedules:pause:sync",
        "schedules:pause:missing",
        "schedules:pause",
        "schedules",
    ):
        assert not await guard.allowed(refused)
    live.approved.discard("jobs/run-as/run-schedule")
    for op in (
        "schedules:pause:daily",
        "schedules:resume:daily",
        "schedules:read:daily",
        "schedules:fire:daily",
    ):
        assert not await guard.allowed(op)
    assert await guard.allowed("jobs:start:sync")


async def test_unknown_operation_prefixes_fail_closed():
    live = Live(set())
    guard = PermissionGuard(cast(LiveGrants, live), frozenset())
    assert not await guard.allowed("unknown:op:target")
    assert not await guard.allowed("bogus")
    assert not await guard.allowed("")
    assert live.asked == []


async def test_revoking_the_graph_write_stops_writes_but_not_reads(tmp_path: Path):
    settings = {"graph_data": SETTINGS["graph_data"]}
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    requests = await ledger.submit(
        "review-queue", "r1", SHA, permission_drafts(settings), requested_by="author"
    )
    for request in requests:
        await ledger.decide(
            request.id,
            "approve",
            OPS,
            decision_id=f"d-{request.id}",
            expected_version=1,
        )
    grants = await ledger.grants("review-queue", "r1")
    caps = HostCapabilities(
        Gate(),
        Capture(),
        settings,
        graph=GraphBindingConfig(SqliteGraphStore(tmp_path / "g.db")),
        permissions=PermissionBindingConfig(ledger, "review-queue", "r1", grants),
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")
    work = graph(caps.context(scope))
    await work.apply([PutNode("person", "sam", {}, ABSENT)], request_id="k1")
    write = next(r for r in requests if r.key == "graph/write/work")
    await ledger.revoke(ledger._state.granted[write.id], "audit finding", OPS)
    with pytest.raises(GraphError) as denied:
        await work.apply([PutNode("person", "kim", {}, ABSENT)], request_id="k2")
    assert denied.value.code == "permission_denied"
    assert (await work.get_node("person", "sam")) is not None


def test_connections_to_one_host_share_its_request():
    def connection(id: str, methods: list[str], auth: object, **limits: int):
        more = {"limits": limits} if limits else {}
        return {"id": id, "host": "a.example.com", "methods": methods, **more} | (
            {"auth": auth} if auth else {}
        )

    person = {"person": {"audience": "crm"}}
    drafts = permission_drafts({
        "connections": [
            connection("read", ["GET"], person, timeout_ms=100, response_bytes=9),
            connection("write", ["POST"], person, timeout_ms=200),
            connection("app", ["GET"], {"secret": {"purpose": "crm"}}, timeout_ms=50),
        ]
    })
    assert {d.key: (dict(d.params), d.risk) for d in drafts} == {
        "egress/host/a.example.com": (
            {"methods": ["GET", "POST"], "timeout_ms": 200},
            "external",
        ),
        "egress/person/crm@a.example.com": (
            {"audience": "crm", "host": "a.example.com"},
            "credential",
        ),
        "secrets/send/crm@a.example.com": (
            {"purpose": "crm", "host": "a.example.com"},
            "credential",
        ),
    }
    assert len(drafts) == 3
