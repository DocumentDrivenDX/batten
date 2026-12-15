import pytest
from batten.capabilities import HostCapabilities, JobsBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.jobs import JobsError, StoreBackend, job, schedule
from batten.jobs.memory import MemoryStore

SETTINGS = {
    "jobs": [{"id": "import", "function": "run-import", "max_concurrency": 1}],
    "schedules": [
        {
            "id": "nightly",
            "function": "run-import",
            "when": "0 2 * * *",
            "timezone": "UTC",
        }
    ],
}


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


def build(settings=SETTINGS):
    gate, capture, store = Gate(), Capture(), MemoryStore()
    caps = HostCapabilities(
        gate, capture, settings, jobs=JobsBindingConfig(StoreBackend(store))
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    return caps.context(scope), gate, capture, store


def test_declared_jobs_need_a_binding_and_bad_declarations_are_refused():
    with pytest.raises(JobsError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    with pytest.raises(JobsError, match="invalid_request"):
        HostCapabilities(
            Gate(),
            Capture(),
            {
                "schedules": [
                    {"id": "x", "function": "f", "when": "bad", "timezone": "UTC"}
                ]
            },
            jobs=JobsBindingConfig(StoreBackend(MemoryStore())),
        )


async def test_start_runs_as_the_calling_person_and_is_audited():
    context, _, capture, store = build()
    run = await job(context, "import").start({"file": "a"}, run_key="k1")
    record = await run.record()
    assert (record.state, record.started_by, record.origin) == ("queued", "alex", "api")
    assert capture.frames[:2] == [
        ("alex", "jobs:start:import", "started", True),
        ("alex", "jobs:start:import", "ok", True),
    ]
    assert len(await store.runs("import", 10)) == 1


async def test_closed_scope_refuses_and_starts_nothing():
    context, gate, capture, store = build()
    gate.live = False
    with pytest.raises(JobsError, match="permission_denied"):
        await job(context, "import").start({}, run_key="k1")
    assert await store.runs("import", 10) == []
    assert capture.frames == [("alex", "jobs:start:import", "permission_denied", True)]


async def test_schedule_client_pauses_and_lists_firings():
    context, _, capture, _ = build()
    nightly = schedule(context, "nightly")
    await nightly.pause()
    assert (await context.jobs().schedule("nightly").next_firings(1))[0].hour == 2
    assert capture.frames == [
        ("alex", "schedules:pause:nightly", "started", True),
        ("alex", "schedules:pause:nightly", "ok", True),
    ]
