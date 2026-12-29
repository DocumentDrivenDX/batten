"""The PostgreSQL run store: what the shared store tests cannot say about two instances."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from batten.jobs import JobsError, JobSpec, ScheduleSpec, StoreBackend, Supervisor
from batten.postgres import StoreUnavailable
from job_store_support import Make

pytestmark = pytest.mark.integration
START = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
SPEC = JobSpec("import", "run-import")
LEASE = timedelta(seconds=60)


class Time:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


async def queue(store, count: int, spec: JobSpec = SPEC) -> list[str]:
    ids = []
    for n in range(count):
        record, created = await store.insert_run(
            spec,
            f"k{n}",
            {"n": n, "nested": {"a": [1, 2]}},
            origin="api",
            schedule=None,
            started_by="ada",
            now=START,
        )
        assert created
        ids.append(record.run_id)
    return ids


async def test_instances_claim_each_run_once_and_inputs_survive(
    make_jobs: Make,
) -> None:
    first, second = make_jobs(), make_jobs()
    await queue(first, 6)
    one, two = await asyncio.gather(first.claim(4, START), second.claim(4, START))
    claimed = one + two
    assert len({c.record.run_id for c in claimed}) == len(claimed) == 6
    assert sorted(int(str(c.inputs["n"])) for c in claimed) == list(range(6))
    assert {c.record.state for c in claimed} == {"running"}
    assert all(c.inputs["nested"] == {"a": [1, 2]} for c in claimed)
    assert await first.claim(4, START) == []


async def test_a_key_makes_one_run_however_many_instances_insert_it(
    make_jobs: Make,
) -> None:
    stores = [make_jobs() for _ in range(3)]
    found = await asyncio.gather(
        *(
            s.insert_run(
                SPEC,
                "same",
                {},
                origin="api",
                schedule=None,
                started_by=None,
                now=START,
            )
            for s in stores * 2
        )
    )
    assert len({record.run_id for record, _ in found}) == 1
    assert [created for _, created in found].count(True) == 1


async def test_a_firing_is_one_run_across_job_names_and_instances(
    make_jobs: Make,
) -> None:
    first, second = make_jobs(), make_jobs()
    key = "schedule:nightly:20260105T120000Z"
    made = await asyncio.gather(
        first.insert_run(
            JobSpec("a", "f"),
            key,
            {},
            origin="schedule",
            schedule="nightly",
            started_by=None,
            now=START,
        ),
        second.insert_run(
            JobSpec("b", "f"),
            key,
            {},
            origin="schedule",
            schedule="nightly",
            started_by=None,
            now=START,
        ),
    )
    assert made[0][0].run_id == made[1][0].run_id
    assert sorted(created for _, created in made) == [False, True]


async def test_concurrency_is_one_limit_across_instances(make_jobs: Make) -> None:
    spec = JobSpec("import", "run-import", max_concurrency=2)
    stores = [make_jobs() for _ in range(4)]

    async def start(store, n: int):
        try:
            await store.insert_run(
                spec,
                f"k{n}",
                {},
                origin="api",
                schedule=None,
                started_by=None,
                now=START,
            )
        except JobsError as error:
            return error.code
        return "queued"

    outcomes = await asyncio.gather(*(start(s, n) for n, s in enumerate(stores * 2)))
    assert sorted(outcomes) == ["backpressure"] * 6 + ["queued"] * 2


async def test_only_a_run_whose_instance_stopped_is_interrupted(
    make_jobs: Make,
) -> None:
    time = Time()
    dead = make_jobs(lease=LEASE, clock=time)
    live = make_jobs(lease=LEASE, clock=time)
    ids = await queue(dead, 3)
    gone = await dead.claim(3, START)
    assert {c.record.run_id for c in gone} == set(ids)
    others = await queue(live, 2, JobSpec("other", "run-other"))
    await live.claim(2, START)

    time.now = START + timedelta(seconds=50)
    await live.cancel_requested()
    assert await live.interrupt_running(time.now) == []

    time.now = START + timedelta(seconds=70)
    await live.cancel_requested()
    assert await live.interrupt_running(time.now) == ids
    assert await live.interrupt_running(time.now) == []
    for run_id in ids:
        record = await live.get("import", run_id)
        assert record is not None
        assert (record.state, record.code) == ("failed", "interrupted")
        assert record.finished_at == time.now
    for run_id in others:
        record = await live.get("other", run_id)
        assert record is not None and record.state == "running"

    await dead.finish(ids[0], "succeeded", None, time.now)
    after = await live.get("import", ids[0])
    assert after is not None and after.code == "interrupted"


async def test_an_interrupted_run_is_never_run_again(make_jobs: Make) -> None:
    time = Time()
    first = make_jobs(lease=LEASE, clock=time)
    await queue(first, 1)
    await first.claim(1, START)
    second = make_jobs(lease=LEASE, clock=time)
    time.now = START + timedelta(minutes=5)
    assert len(await second.interrupt_running(time.now)) == 1
    assert await second.claim(4, time.now) == []


class Recorder:
    def __init__(self) -> None:
        self.ran: list[str] = []

    async def run(self, spec, inputs, record) -> None:
        self.ran.append(record.run_key)


async def test_two_supervisors_make_one_run_of_a_firing(make_jobs: Make) -> None:
    time = Time()
    schedule = ScheduleSpec("every", "run-import", "* * * * *", "UTC")
    runners = [Recorder(), Recorder()]
    supervisors = [
        Supervisor(make_jobs(), runner, [SPEC], [schedule], clock=time)
        for runner in runners
    ]
    shared = make_jobs()
    await shared.arm("every", START - timedelta(minutes=2))
    time.now = START + timedelta(seconds=5)
    await asyncio.gather(*(s.tick() for s in supervisors))
    await asyncio.gather(*(s.drain() for s in supervisors))
    assert sum(len(r.ran) for r in runners) == 1
    runs = await shared.schedule_runs("every", 10)
    assert len(runs) == 1 and runs[0].state == "succeeded"


async def test_one_application_never_sees_another_applications_runs(
    make_jobs: Make,
) -> None:
    mine, theirs = make_jobs(), make_jobs(application="someone-else")
    ids = await queue(mine, 2)
    assert await theirs.claim(10, START) == []
    assert await theirs.get("import", ids[0]) is None
    assert await theirs.runs("import", 10) == []
    assert await theirs.interrupt_running(START + timedelta(days=1)) == []
    await theirs.cancel("import", ids[0], START)
    untouched = await mine.get("import", ids[0])
    assert untouched is not None and untouched.state == "queued"


async def test_schedule_state_is_kept_per_application(make_jobs: Make) -> None:
    mine, theirs = make_jobs(), make_jobs(application="someone-else")
    armed = await mine.arm("nightly", START)
    assert await mine.arm("nightly", START + timedelta(days=1)) == armed == START
    await mine.set_paused("nightly", True)
    await mine.suspend("other", "access_lost")
    assert (await mine.schedule_state("nightly")).paused
    assert (await mine.schedule_state("other")).suspended == "access_lost"
    assert not (await theirs.schedule_state("nightly")).paused
    await mine.set_paused("other", False)
    assert (await mine.schedule_state("other")).suspended is None


async def test_the_runtime_role_cannot_delete_a_run(make_jobs: Make) -> None:
    store = make_jobs()
    await queue(store, 1)

    async def work(cur) -> None:
        await cur.execute("DELETE FROM batten_store.job_runs")

    with pytest.raises(StoreUnavailable):
        await store._source.run(work)
    assert len(await store.runs("import", 10)) == 1


async def test_a_store_that_cannot_be_reached_says_the_capability_is_unavailable(
    make_jobs: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_jobs()

    async def refused(work, **_) -> None:
        raise StoreUnavailable

    monkeypatch.setattr(store._source, "run", refused)
    with pytest.raises(JobsError) as error:
        await store.runs("import", 1)
    assert error.value.code == "capability_unavailable"


async def test_the_backend_reads_a_run_through_this_store(make_jobs: Make) -> None:
    store = make_jobs()
    backend = StoreBackend(store, lambda: START)
    record = await backend.start(SPEC, "k", {"x": 1}, "ada")
    assert (await backend.get("import", record.run_id)) == record
