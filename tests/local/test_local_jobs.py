"""Local jobs: service identity, host-executed runs and the supervisor loop. No database."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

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
from batten.hosting.local._identity import LocalIdentities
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


async def build(tmp_path: Path):
    identities = LocalIdentities(PEOPLE, max_sessions=4, ttl_seconds=60)
    capture, execution, gate = Capture(), Recording(), Gate()
    store = SqliteStore(tmp_path / "jobs.sqlite3")
    caps = HostCapabilities(
        gate, capture, SETTINGS, jobs=JobsBindingConfig(StoreBackend(store))
    )
    operations = (
        Operation("submit", True),
        Operation("run-import", True),
        Operation("fail", True),
    )
    host = create_host(
        HostConfig(ARTIFACT, operations, 4, 5.0),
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
    await jobs.store.claim(
        1, jobs.supervisor._clock()
    )  # a dead process left it running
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
