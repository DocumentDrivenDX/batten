import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from batten.contracts import Actor
from batten.jobs import (
    JobsError,
    JobSpec,
    ScheduleSpec,
    Store,
    StoreBackend,
    Supervisor,
    create_jobs,
    due_firings,
    parse_jobs,
    parse_schedules,
)
from batten.jobs._cron import next_firings, recurrence
from batten.jobs.memory import MemoryStore
from batten.jobs.sqlite import SqliteStore

START = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)  # a Monday
ACTOR = Actor("ada")


def utc(*args):
    return datetime(*args, tzinfo=UTC)


class Clock:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


class Recorder:
    """Executor that records what ran and can be told to fail, wait or hang."""

    def __init__(self):
        self.ran = []
        self.code = None
        self.gate = None

    async def run(self, spec, inputs, record):
        self.ran.append((spec.id, dict(inputs), record.run_key))
        if self.gate is not None:
            await self.gate.wait()
        return inputs.get("fail") or self.code


class Refusing:
    def __init__(self):
        self.seen = []

    async def check(self, operation):
        raise JobsError("permission_denied", operation)

    async def observe(self, operation, outcome, mutation):
        self.seen.append((operation, outcome, mutation))


FACTORY: dict[str, Callable[[], Store]] = {"make": MemoryStore}


@pytest.fixture(params=["memory", "sqlite"], autouse=True)
def store_kind(request, tmp_path):
    if request.param == "memory":
        FACTORY["make"] = MemoryStore
    else:
        counter = iter(range(1000))
        FACTORY["make"] = lambda: SqliteStore(tmp_path / f"jobs{next(counter)}.db")


def client(jobs=(), schedules=(), authority=None, clock=None, store=None):
    clock = clock or Clock()
    store = store or FACTORY["make"]()
    return create_jobs(
        jobs, schedules, StoreBackend(store, clock), ACTOR, authority, clock
    ), store


def test_parse_jobs_and_schedules_accept_wrapped_or_bare_lists():
    jobs = parse_jobs({"jobs": [{"id": "import", "function": "run-import"}]})
    assert jobs == parse_jobs([{"id": "import", "function": "run-import"}])
    rows = [{"id": "nightly", "function": "run-import", "when": "0 2 * * *"}]
    rows[0]["timezone"] = "America/New_York"
    assert parse_schedules({"schedules": rows})[0].catch_up == "none"


@pytest.mark.parametrize(
    "raw",
    [
        [{"id": "Bad", "function": "f"}],
        [{"id": "a", "function": "f"}, {"id": "a", "function": "g"}],
        [{"id": "a", "function": "f", "timeout_ms": 0}],
        [{"id": "a", "function": "f", "extra": 1}],
        "jobs",
    ],
)
def test_parse_jobs_refuses_bad_declarations(raw):
    with pytest.raises(JobsError) as error:
        parse_jobs(raw)
    assert error.value.code == "invalid_request"


@pytest.mark.parametrize(
    "when,zone",
    [
        ("* * * *", "UTC"),
        ("61 * * * *", "UTC"),
        ("*/0 * * * *", "UTC"),
        ("0 0 * * *", "Not/AZone"),
        ("R/PT1H", "UTC"),
        ("R/2026-01-01T00:00:00/PT1H", "UTC"),
        ("R/2026-01-01T00:00:00Z/PT30S", "UTC"),
    ],
)
def test_recurrence_refuses_bad_rules(when, zone):
    with pytest.raises(JobsError) as error:
        recurrence(when, zone)
    assert error.value.code == "invalid_request"


def test_cron_steps_ranges_and_lists():
    rule = recurrence("*/15 9-10 * * 1,3", "UTC")
    first = next_firings(rule, START, 5)
    assert first == [
        utc(2026, 1, 7, 9, 0),
        utc(2026, 1, 7, 9, 15),
        utc(2026, 1, 7, 9, 30),
        utc(2026, 1, 7, 9, 45),
        utc(2026, 1, 7, 10, 0),
    ]


def test_cron_day_of_month_or_weekday_when_both_restricted():
    rule = recurrence("0 0 13 * 5", "UTC")  # the 13th, or any Friday
    days = [f.day for f in next_firings(rule, utc(2026, 2, 1), 5)]
    assert days == [6, 13, 20, 27, 6]  # Fridays, plus the 13th (a Friday in Feb 2026)
    march = [f.day for f in next_firings(rule, utc(2026, 3, 7), 3)]
    assert march == [13, 20, 27]
    june = [f.day for f in next_firings(rule, utc(2026, 6, 1), 3)]
    assert june == [
        5,
        12,
        13,
    ]  # Friday the 12th, then Saturday the 13th by day-of-month


def test_cron_leap_day_and_sunday_as_seven():
    leap = recurrence("0 0 29 2 *", "UTC")
    assert next_firings(leap, utc(2026, 1, 1), 1) == [utc(2028, 2, 29)]
    sunday = recurrence("0 0 * * 7", "UTC")
    assert next_firings(sunday, START, 1) == [utc(2026, 1, 11)]


def test_cron_in_zone_skips_nonexistent_and_fires_repeated_hour_once():
    rule = recurrence("30 2 * * *", "America/New_York")
    after = utc(2026, 3, 7, 12)
    fires = next_firings(rule, after, 2)
    # 2026-03-08 02:30 does not exist in New York, so that day has no firing.
    assert fires == [utc(2026, 3, 9, 6, 30), utc(2026, 3, 10, 6, 30)]
    fall = recurrence("30 1 * * *", "America/New_York")
    day = next_firings(fall, utc(2026, 11, 1, 0), 2)
    assert day[0] == utc(2026, 11, 1, 5, 30)  # first 01:30 only, not also 06:30
    assert day[1] == utc(2026, 11, 2, 6, 30)


def test_interval_fires_on_the_grid():
    rule = recurrence("R/2026-01-01T00:00:00Z/PT1H30M", "UTC")
    assert next_firings(rule, utc(2025, 12, 1), 1) == [utc(2026, 1, 1)]
    assert next_firings(rule, utc(2026, 1, 1, 0, 1), 2) == [
        utc(2026, 1, 1, 1, 30),
        utc(2026, 1, 1, 3, 0),
    ]


def test_due_firings_none_skips_missed_and_latest_fires_once():
    rule = recurrence("*/10 * * * *", "UTC")
    armed = utc(2026, 1, 5, 12, 0)
    now = utc(2026, 1, 5, 13, 5, 20)  # downtime: six firings missed
    assert due_firings(rule, "none", armed, None, now) == []
    assert due_firings(rule, "latest", armed, None, now) == [utc(2026, 1, 5, 13, 0)]
    on_time = utc(2026, 1, 5, 13, 0, 20)
    assert due_firings(rule, "none", armed, None, on_time) == [utc(2026, 1, 5, 13, 0)]


def test_due_firings_latest_finds_the_current_slot_without_a_long_walk():
    # A schedule armed long ago must not walk every missed slot (CONTRACT-020 rule 2).
    now = utc(2026, 12, 21, 12, 0, 30)
    armed = now - timedelta(days=80, seconds=30)  # 115,200 minutely slots behind
    latest = utc(2026, 12, 21, 12, 0)
    assert due_firings(recurrence("* * * * *", "UTC"), "latest", armed, None, now) == [
        latest
    ]
    assert due_firings(
        recurrence(f"R/{armed.isoformat()}/PT1M", "UTC"), "latest", armed, None, now
    ) == [latest]
    stale_last = utc(2026, 12, 10, 22, 40)
    assert due_firings(
        recurrence("*/10 * * * *", "UTC"), "latest", armed, stale_last, now
    ) == [utc(2026, 12, 21, 12, 0)]
    quiet = utc(2026, 12, 21, 11, 59, 50)  # annual rule: nothing due in range
    assert (
        due_firings(recurrence("0 0 1 1 *", "UTC"), "latest", armed, None, quiet) == []
    )


async def test_start_is_idempotent_by_run_key_and_reads_back():
    jobs, _ = client([JobSpec("import", "run-import")])
    job = jobs.job("import")
    first = await job.start({"file": "a"}, run_key="batch-1")
    again = await job.start({"file": "b"}, run_key="batch-1")
    other = await job.start({}, run_key="batch-2")
    assert first.run_id == again.run_id != other.run_id
    record = await first.record()
    assert (record.state, record.started_by, record.origin) == ("queued", "ada", "api")
    assert [r.run_key for r in await job.runs()] == ["batch-2", "batch-1"]
    assert [r.run_key for r in await job.runs(1)] == ["batch-2"]


async def test_unknown_job_run_and_bad_arguments_are_refused():
    jobs, _ = client([JobSpec("import", "run-import")])
    with pytest.raises(JobsError, match="unknown_job"):
        jobs.job("missing")
    with pytest.raises(JobsError, match="unknown_schedule"):
        jobs.schedule("missing")
    job = jobs.job("import")
    for key in ("", "has space", "x" * 129):
        with pytest.raises(JobsError, match="invalid_request"):
            await job.start({}, run_key=key)
    with pytest.raises(JobsError, match="invalid_request"):
        await job.start({"n": float("nan")}, run_key="k")
    with pytest.raises(JobsError, match="invalid_request"):
        await job.start({"big": "x" * 70000}, run_key="k")
    run = await job.start({}, run_key="k")
    other, _ = client([JobSpec("report", "run-report")])
    with pytest.raises(JobsError, match="unknown_run"):
        await other.job("report")._owner.read(
            JobSpec("report", "run-report"), run.run_id
        )


async def test_denied_start_queues_nothing_and_is_audited():
    authority = Refusing()
    jobs, store = client([JobSpec("import", "run-import")], authority=authority)
    with pytest.raises(JobsError, match="permission_denied"):
        await jobs.job("import").start({}, run_key="k")
    assert await store.runs("import", 10) == []
    assert authority.seen == [("jobs:start:import", "permission_denied", True)]


async def test_max_concurrency_applies_backpressure_until_a_run_finishes():
    jobs, store = client([JobSpec("import", "run-import", max_concurrency=1)])
    job = jobs.job("import")
    first = await job.start({}, run_key="a")
    with pytest.raises(JobsError, match="backpressure"):
        await job.start({}, run_key="b")
    assert (
        await job.start({}, run_key="a")
    ).run_id == first.run_id  # replay is not new work
    await store.cancel("import", first.run_id, START)
    await job.start({}, run_key="b")


async def test_supervisor_runs_queued_work_with_inputs_and_records_outcomes():
    spec = JobSpec("import", "run-import")
    jobs, store = client([spec])
    runner = Recorder()
    supervisor = Supervisor(store, runner, [spec], clock=Clock())
    ok = await jobs.job("import").start({"file": "a"}, run_key="one")
    bad = await jobs.job("import").start({"fail": "bad_input"}, run_key="two")
    await supervisor.tick()
    await supervisor.drain()
    assert (await ok.record()).state == "succeeded"
    done = await bad.record()
    assert (done.state, done.code, done.finished_at) == ("failed", "bad_input", START)
    assert runner.ran[0][:2] == ("import", {"file": "a"})


async def test_executor_exception_fails_the_run_without_stopping_others():
    spec = JobSpec("import", "run-import")
    jobs, store = client([spec])

    class Boom:
        async def run(self, spec, inputs, record):
            raise RuntimeError("secret detail")

    supervisor = Supervisor(store, Boom(), [spec], clock=Clock())
    run = await jobs.job("import").start({}, run_key="k")
    await supervisor.tick()
    await supervisor.drain()
    record = await run.record()
    assert (record.state, record.code) == ("failed", "execution_error")


async def test_timeout_marks_run_timed_out():
    spec = JobSpec("import", "run-import", timeout_ms=20)
    jobs, store = client([spec])
    runner = Recorder()
    runner.gate = asyncio.Event()  # never set: the run hangs
    supervisor = Supervisor(store, runner, [spec], clock=Clock())
    run = await jobs.job("import").start({}, run_key="k")
    await supervisor.tick()
    await supervisor.drain()
    record = await run.record()
    assert (record.state, record.code) == ("timed_out", "run_timeout")


async def test_cancel_queued_and_running_runs():
    spec = JobSpec("import", "run-import")
    jobs, store = client([spec])
    runner = Recorder()
    runner.gate = asyncio.Event()
    supervisor = Supervisor(store, runner, [spec], clock=Clock(), capacity=1)
    running = await jobs.job("import").start({}, run_key="a")
    queued = await jobs.job("import").start({}, run_key="b")
    await supervisor.tick()
    await asyncio.sleep(0)
    assert (await queued.cancel()).state == "cancelled"
    await running.cancel()
    assert await running.status() == "running"  # flagged, not yet stopped
    await supervisor.tick()
    await supervisor.drain()
    assert (await running.record()).state == "cancelled"
    assert [name for name, *_ in runner.ran] == [
        "import"
    ]  # the cancelled queue entry never ran


async def test_schedule_fires_once_per_instant_even_with_two_supervisors():
    clock = Clock()
    spec = JobSpec("import", "run-import")
    schedule = ScheduleSpec("nightly", "run-import", "*/10 * * * *", "UTC")
    jobs, store = client([spec], [schedule], clock=clock)
    a, b = Recorder(), Recorder()
    one = Supervisor(store, a, [spec], [schedule], clock=clock)
    two = Supervisor(store, b, [spec], [schedule], clock=clock)
    await one.tick()  # arms at 12:00
    clock.advance(minutes=10, seconds=5)
    await asyncio.gather(one.tick(), two.tick())
    await one.drain()
    await two.drain()
    assert len(a.ran) + len(b.ran) == 1
    history = await jobs.schedule("nightly").history()
    assert [(r.origin, r.schedule) for r in history] == [("schedule", "nightly")]
    assert history[0].started_by is None


async def test_paused_schedule_does_not_fire_and_resume_does_not_replay():
    clock = Clock()
    spec = JobSpec("import", "run-import")
    schedule = ScheduleSpec("nightly", "run-import", "*/10 * * * *", "UTC")
    jobs, store = client([spec], [schedule], clock=clock)
    runner = Recorder()
    supervisor = Supervisor(store, runner, [spec], [schedule], clock=clock)
    await supervisor.tick()
    await jobs.schedule("nightly").pause()
    clock.advance(minutes=35)
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []
    await jobs.schedule("nightly").resume()
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []  # missed firings are skipped under catch_up none


async def test_lost_access_suspends_the_schedule_with_a_reason():
    clock = Clock()
    spec = JobSpec("import", "run-import")
    schedule = ScheduleSpec("nightly", "run-import", "*/10 * * * *", "UTC")
    _, store = client([spec], [schedule], clock=clock)
    allowed = {"ok": True}

    async def access(_schedule):
        return allowed["ok"]

    runner = Recorder()
    supervisor = Supervisor(
        store, runner, [spec], [schedule], clock=clock, access=access
    )
    await supervisor.tick()
    allowed["ok"] = False
    clock.advance(minutes=10, seconds=5)
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []
    assert (await store.schedule_state("nightly")).suspended == "access_lost"


async def test_next_firings_uses_the_schedule_zone():
    schedule = ScheduleSpec("daily", "run-import", "0 9 * * *", "Asia/Tokyo")
    jobs, _ = client([], [schedule])
    assert await jobs.schedule("daily").next_firings(2) == [
        utc(2026, 1, 6, 0, 0),
        utc(2026, 1, 7, 0, 0),
    ]
    with pytest.raises(JobsError, match="invalid_request"):
        await jobs.schedule("daily").next_firings(0)


async def test_sqlite_store_is_durable_and_never_double_claims(tmp_path):
    path = tmp_path / "shared.db"
    spec = JobSpec("import", "run-import")
    first, second = SqliteStore(path), SqliteStore(path)
    for n in range(6):
        await first.insert_run(
            spec,
            f"k{n}",
            {"n": n},
            origin="api",
            schedule=None,
            started_by="ada",
            now=START,
        )
    one, two = await asyncio.gather(first.claim(4, START), second.claim(4, START))
    ids = [c.record.run_id for c in one + two]
    assert len(ids) == len(set(ids)) == 6
    assert sorted(str(c.inputs["n"]) for c in one + two) == [str(n) for n in range(6)]
    reopened = SqliteStore(path)
    assert {r.state for r in await reopened.runs("import", 10)} == {"running"}
    assert await reopened.interrupt_running(START) == 6
    records = await reopened.runs("import", 10)
    assert {(r.state, r.code) for r in records} == {("failed", "interrupted")}


async def test_supervisor_recover_fails_orphaned_runs_without_rerunning_them():
    spec = JobSpec("import", "run-import")
    jobs, store = client([spec])
    run = await jobs.job("import").start({}, run_key="k")
    await store.claim(1, START)  # a previous process claimed it, then died
    runner = Recorder()
    supervisor = Supervisor(store, runner, [spec], clock=Clock())
    assert await supervisor.recover() == 1
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []
    record = await run.record()
    assert (record.state, record.code) == ("failed", "interrupted")


async def test_schedule_dispatch_is_bound_to_schedule_function_on_id_collision():
    clock = Clock()
    job_specs = [
        JobSpec("nightly", "run-job", max_concurrency=1),
        JobSpec("cleanup", "run-other"),
    ]
    schedule_specs = [
        ScheduleSpec("nightly", "nightly", "*/10 * * * *", "UTC"),
        ScheduleSpec("hourly", "cleanup", "*/10 * * * *", "UTC"),
    ]
    jobs, store = client(job_specs, schedule_specs, clock=clock)
    seen = []

    class Trace:
        async def run(self, spec, inputs, record):
            seen.append((spec.function, record.origin, record.schedule))
            return None

    supervisor = Supervisor(store, Trace(), job_specs, schedule_specs, clock=clock)
    await supervisor.tick()  # arms at 12:00
    clock.advance(minutes=10, seconds=5)
    await supervisor.tick()
    await supervisor.drain()
    assert set(seen) == {
        ("nightly", "schedule", "nightly"),
        ("cleanup", "schedule", "hourly"),
    }
    assert await jobs.job("nightly").runs() == [] == await jobs.job("cleanup").runs()
    history = await jobs.schedule("nightly").history()
    assert [(r.origin, r.schedule) for r in history] == [("schedule", "nightly")]

    seen.clear()
    await jobs.job("nightly").start({}, run_key="api-1")
    await supervisor.tick()
    await supervisor.drain()
    assert seen == [("run-job", "api", None)]

    seen.clear()
    colliding = JobSpec("nightly", "run-job")
    inserted = {}
    for key, sched in (("legacy-declared", "nightly"), ("legacy-missing", "missing")):
        inserted[sched], _ = await store.insert_run(
            colliding,
            key,
            {},
            origin="schedule",
            schedule=sched,
            started_by=None,
            now=clock(),
        )
    await supervisor.tick()
    await supervisor.drain()
    assert seen == [("nightly", "schedule", "nightly")]
    failed = await store.get("nightly", inserted["missing"].run_id)
    assert failed is not None and (failed.state, failed.code) == (
        "failed",
        "unknown_job",
    )
