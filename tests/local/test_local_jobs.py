from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from _loop_clock import Stalled
from batten.asgi import LocalIdentities
from batten.capabilities import HostCapabilities, JobsBindingConfig
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local._jobs import LocalJobs
from batten.jobs import StoreBackend, job
from batten.jobs.sqlite import SqliteStore
from batten.runtime import Host, create_host

ARTIFACT = ArtifactRef("app", "digest")
PEOPLE = {
    "alex": {"profile": {"name": "Alex"}, "operations": ["submit"]},
    "worker": {"profile": {"name": "Worker"}, "operations": ["run-import", "fail"]},
}
SETTINGS = {
    "jobs": [
        {"id": "import", "function": "run-import"},
        {"id": "bad", "function": "fail"},
    ],
    "schedules": [
        {
            "id": "every",
            "function": "run-import",
            "when": "* * * * *",
            "timezone": "UTC",
        }
    ],
}


class Capture:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str]] = []

    @asynccontextmanager
    async def scope(self, actor, operation, invocation):
        yield

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status))


class Recording:
    def __init__(self) -> None:
        self.calls: list[OperationCall] = []

    async def prepare(self):
        return None

    async def invoke(self, call):
        self.calls.append(call)
        if call.operation == "fail":
            return OperationOutcome("denied", "x", {}, "nope")
        return OperationOutcome("succeeded", "x", {})

    async def aclose(self):
        return None


class Gate:
    host: Host | None = None

    def scope_active(self, scope):
        return self.host is not None and self.host.scope_active(scope)


async def build(
    tmp_path: Path,
    *,
    timeout_ms: int | None = None,
    declared: float | None = None,
    ceiling: float | None = None,
    execution: Recording | Stalled | None = None,
):
    identities = LocalIdentities(PEOPLE, max_sessions=4, ttl_seconds=60)
    capture, execution, gate = Capture(), execution or Recording(), Gate()
    store = SqliteStore(tmp_path / "jobs.sqlite3")
    settings = SETTINGS
    if timeout_ms is not None:
        first = {**SETTINGS["jobs"][0], "timeout_ms": timeout_ms}
        settings = {**SETTINGS, "jobs": [first]}
    caps = HostCapabilities(
        gate, capture, settings, jobs=JobsBindingConfig(StoreBackend(store))
    )
    operations = (
        Operation("submit", True),
        replace(Operation("run-import", True), timeout_seconds=declared),
        Operation("fail", True),
    )
    host = create_host(
        HostConfig(ARTIFACT, operations, 4, 30.0, max_job_seconds=ceiling),
        HostServices(identities, capture, execution, "owned"),
    )
    gate.host = host
    await host.start()
    await host.admit(ARTIFACT)
    jobs = LocalJobs(
        store, host, identities, "worker", caps.job_specs, caps.schedule_specs, 0.05
    )
    return host, jobs, caps, identities, execution, capture


def test_service_actor_is_batch_scoped_to_grants_and_never_a_login() -> None:
    people = LocalIdentities(PEOPLE, max_sessions=4, ttl_seconds=60)
    actor = people.service("worker")
    assert actor is not None and actor.kind == "batch"
    assert people.resolve(actor.session) == actor
    assert people.can("worker", "run-import") and not people.can("worker", "submit")
    assert people.service("mallory") is None
    people.release(actor)
    assert people.resolve(actor.session) is None
    people.revoke("worker")
    assert people.service("worker") is None and not people.can("worker", "fail")


async def test_a_started_run_executes_the_operation_as_the_service_identity(
    tmp_path: Path,
) -> None:
    host, jobs, caps, _, execution, capture = await build(tmp_path)
    scope = await host.open_scope(Actor("alex"), "req")
    context = caps.context(scope)
    run = await job(context, "import").start({"file": "a"}, run_key="k1")
    await jobs.tick()
    await jobs.supervisor.drain()
    record = await run.record()
    assert (record.state, record.started_by) == ("succeeded", "alex")
    (call,) = execution.calls
    assert (call.operation, dict(call.inputs)) == ("run-import", {"file": "a"})
    assert call.actor.subject == "worker" and call.actor.kind == "batch"
    assert call.actor != Actor("alex") and call.key == run.run_id
    assert ("worker", "run-import", "succeeded") in capture.frames
    await host.close_scope(scope)
    await host.aclose()


async def test_a_refused_operation_fails_the_run_with_its_code(tmp_path: Path) -> None:
    host, jobs, caps, _, _, _ = await build(tmp_path)
    scope = await host.open_scope(Actor("alex"), "req")
    run = await job(caps.context(scope), "bad").start({}, run_key="k")
    await jobs.tick()
    await jobs.supervisor.drain()
    record = await run.record()
    assert (record.state, record.code) == ("failed", "nope")
    await host.close_scope(scope)
    await host.aclose()


async def test_revoked_service_identity_suspends_schedules_and_fails_runs(
    tmp_path: Path,
) -> None:
    host, jobs, caps, identities, execution, _ = await build(tmp_path)
    scope = await host.open_scope(Actor("alex"), "req")
    run = await job(caps.context(scope), "import").start({}, run_key="k")
    identities.revoke("worker")
    await jobs.tick()
    await jobs.supervisor.drain()
    assert (await run.record()).code == "service_identity_unavailable"
    assert execution.calls == []
    state = await jobs.store.schedule_state("every")
    assert state.suspended == "access_lost"
    await host.close_scope(scope)
    await host.aclose()


async def test_start_recovers_orphans_then_loops_until_closed(tmp_path: Path) -> None:
    host, jobs, caps, _, execution, _ = await build(tmp_path)
    scope = await host.open_scope(Actor("alex"), "req")
    stale = await job(caps.context(scope), "import").start({}, run_key="old")
    await jobs.store.claim(1, jobs.supervisor._clock())
    await jobs.start()
    await asyncio.sleep(0.01)
    assert (await stale.record()).code == "interrupted"
    fresh = await job(caps.context(scope), "import").start({}, run_key="new")
    for _ in range(100):
        if (await fresh.record()).final:
            break
        await asyncio.sleep(0.02)
    assert (await fresh.record()).state == "succeeded"
    await jobs.aclose()
    assert len(execution.calls) == 1
    await host.close_scope(scope)
    await host.aclose()


async def stalled_run(tmp_path: Path, execution: Stalled, **limits):
    host, jobs, caps, _, _, _ = await build(tmp_path, execution=execution, **limits)
    scope = await host.open_scope(Actor("alex"), "req")
    run = await job(caps.context(scope), "import").start({}, run_key="k")
    await jobs.tick()
    await jobs.supervisor.drain()
    record = await run.record()
    await host.close_scope(scope)
    await host.aclose()
    return record.state, record.code


@pytest.mark.parametrize(
    ("limits", "ended"),
    [
        ({"timeout_ms": 120_000}, ("timed_out", "run_timeout")),
        ({"declared": 120.0}, ("failed", "timeout")),
        ({"declared": 300.0, "timeout_ms": 120_000}, ("timed_out", "run_timeout")),
    ],
)
async def test_a_run_takes_the_longer_time_it_declares(
    tmp_path: Path, limits: dict[str, Any], ended: tuple[str, str]
) -> None:
    execution = Stalled(31.0, 88.0, 2.0)
    assert await stalled_run(tmp_path, execution, ceiling=600.0, **limits) == ended
    assert execution.survived == [31.0, 88.0]


@pytest.mark.parametrize(
    "limits",
    [
        {"timeout_ms": 120_000},
        {"declared": 120.0},
        {"ceiling": 600.0},
    ],
)
async def test_a_run_keeps_the_ordinary_limit(
    tmp_path: Path, limits: dict[str, Any]
) -> None:
    execution = Stalled(29.0, 2.0)
    assert (await stalled_run(tmp_path, execution, **limits))[1] == "timeout"
    assert execution.survived == [29.0]


@pytest.mark.parametrize("limits", [{"timeout_ms": 601_000}, {"declared": 601.0}])
async def test_more_than_the_operator_allows_is_refused_when_the_jobs_are_built(
    tmp_path: Path, limits: dict[str, Any]
) -> None:
    with pytest.raises(ValueError, match="run-import declares 601 .* allows 600"):
        await build(tmp_path, ceiling=600.0, **limits)


async def test_a_function_must_be_an_operation_the_application_declares(
    tmp_path: Path,
) -> None:
    identities = LocalIdentities(
        {"worker": {"profile": {"name": "Worker"}, "operations": ["views_refresh"]}},
        max_sessions=4,
        ttl_seconds=60,
    )
    capture, execution = Capture(), Recording()
    host = create_host(
        HostConfig(ARTIFACT, (Operation("views_refresh", True),), 4, 30.0),
        HostServices(identities, capture, execution, "owned"),
    )
    await host.start()
    await host.admit(ARTIFACT)
    store = SqliteStore(tmp_path / "jobs.sqlite3")
    schedule = {"id": "nightly", "when": "* * * * *", "timezone": "UTC"}

    def caps(function: str) -> HostCapabilities:
        settings = {
            "jobs": [{"id": "refresh", "function": function}],
            "schedules": [{**schedule, "function": function}],
        }
        return HostCapabilities(
            Gate(), capture, settings, jobs=JobsBindingConfig(StoreBackend(store))
        )

    made = caps("views_refresh")
    jobs = LocalJobs(
        store, host, identities, "worker", made.job_specs, made.schedule_specs, 0.05
    )
    now = {"at": datetime(2026, 1, 5, 12, 0, tzinfo=UTC)}
    jobs.supervisor._clock = lambda: now["at"]
    await jobs.tick()
    now["at"] += timedelta(seconds=65)
    await jobs.tick()
    await jobs.supervisor.drain()
    assert [(c.operation, dict(c.inputs)) for c in execution.calls] == [
        ("views_refresh", {})
    ]
    refused = caps("views-refresh")
    with pytest.raises(
        ValueError, match="not an application operation: views-refresh$"
    ):
        LocalJobs(
            store,
            host,
            identities,
            "worker",
            refused.job_specs,
            refused.schedule_specs,
            0.05,
        )


async def test_local_supervisor_dispatches_authorized_schedule_function_on_id_collision(
    tmp_path: Path,
) -> None:

    from batten.capabilities import PermissionBindingConfig, permission_drafts
    from batten.jobs import JobsError
    from batten.permissions import Approver, Ledger, Policy
    from batten.permissions.sqlite import SqliteEventStore

    settings = {
        "jobs": [{"id": "nightly", "function": "run-job"}],
        "schedules": [
            {
                "id": "nightly",
                "function": "nightly",
                "when": "* * * * *",
                "timezone": "UTC",
            }
        ],
    }
    ledger = Ledger(
        SqliteEventStore(tmp_path / "permissions.sqlite3"),
        Policy(),
        lambda: datetime.now(UTC),
    )
    requests = await ledger.submit(
        "app", "r1", "a" * 64, permission_drafts(settings), requested_by="author"
    )
    standing = Approver("ops", frozenset({"operator", "standing-owner"}))
    for request in requests:
        await ledger.decide(
            request.id,
            "approve",
            standing,
            decision_id=f"d-{request.id}",
            expected_version=1,
        )
    grants = await ledger.grants("app", "r1")

    identities = LocalIdentities(
        {
            "worker": {
                "profile": {"name": "Worker"},
                "operations": ["run-job", "nightly"],
            }
        },
        max_sessions=4,
        ttl_seconds=60,
    )
    capture, execution, gate = Capture(), Recording(), Gate()
    store = SqliteStore(tmp_path / "jobs.sqlite3")
    caps = HostCapabilities(
        gate,
        capture,
        settings,
        jobs=JobsBindingConfig(StoreBackend(store)),
        permissions=PermissionBindingConfig(ledger, "app", "r1", grants),
    )
    revoked = next(r for r in requests if r.key == "jobs/run-as/run-job")
    await ledger.revoke(ledger._state.granted[revoked.id], "audit", standing)
    host = create_host(
        HostConfig(
            ARTIFACT, (Operation("run-job", True), Operation("nightly", True)), 4, 30.0
        ),
        HostServices(identities, capture, execution, "owned"),
    )
    gate.host = host
    await host.start()
    await host.admit(ARTIFACT)
    jobs = LocalJobs(
        store,
        host,
        identities,
        "worker",
        caps.job_specs,
        caps.schedule_specs,
        0.05,
        caps.permissions.job_access,
    )
    now = {"at": datetime(2026, 1, 5, 12, 0, tzinfo=UTC)}
    jobs.supervisor._clock = lambda: now["at"]
    await jobs.tick()
    now["at"] += timedelta(seconds=65)
    await jobs.tick()
    await jobs.supervisor.drain()
    assert [call.operation for call in execution.calls] == ["nightly"]

    scope = await host.open_scope(Actor("worker"), "req")
    try:
        with pytest.raises(JobsError) as denied:
            await job(caps.context(scope), "nightly").start({}, run_key="k1")
        assert denied.value.code == "permission_denied"
    finally:
        await host.close_scope(scope)
        await host.aclose()
