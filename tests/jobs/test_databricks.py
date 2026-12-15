import hashlib
import json
from types import SimpleNamespace as NS

import pytest
from batten.contracts import Actor
from batten.jobs import JobsError, JobSpec, ScheduleSpec, create_jobs, to_quartz
from batten.jobs.databricks import DatabricksJobs, SdkFactories, run_state


class Factories:
    def task(self, name, function):
        return {"task_key": name, "function": function}

    def cron(self, quartz, timezone, paused):
        return NS(
            quartz_cron_expression=quartz,
            timezone_id=timezone,
            pause_status="PAUSED" if paused else "UNPAUSED",
        )

    def parameters(self, defaults):
        return dict(defaults)

    def settings(self, **fields):
        return NS(**fields)


class NotFound(Exception):
    """Named as the SDK's `NotFound`: the platform's answer for an unknown run."""


class Api:
    """Shaped like `WorkspaceClient().jobs`; records calls, honors idempotency tokens."""

    def __init__(self):
        self.jobs, self.runs, self.tokens, self.calls = {}, {}, {}, []
        self.next_job = self.next_run = 100

    def list(self, name=None):
        return iter([j for j in self.jobs.values() if j.settings.name == name])

    def create(self, **fields):
        self.calls.append(("create", fields["name"]))
        self.next_job += 1
        self.jobs[self.next_job] = NS(job_id=self.next_job, settings=NS(**fields))
        return NS(job_id=self.next_job)

    def reset(self, job_id, new_settings):
        self.calls.append(("reset", new_settings.name))
        self.jobs[job_id] = NS(job_id=job_id, settings=new_settings)

    def update(self, job_id, new_settings):
        self.calls.append(("update", new_settings.schedule.pause_status))
        self.jobs[job_id].settings.schedule = new_settings.schedule

    def get(self, job_id):
        return self.jobs[job_id]

    def run_now(self, job_id, idempotency_token="", job_parameters=None):
        assert len(idempotency_token) <= 64
        self.calls.append(("run_now", job_id, job_parameters))
        if idempotency_token in self.tokens:
            return NS(run_id=self.tokens[idempotency_token])
        self.next_run += 1
        self.tokens[idempotency_token] = self.next_run
        self.runs[self.next_run] = NS(
            run_id=self.next_run,
            job_id=job_id,
            start_time=1_767_614_400_000,
            end_time=None,
            state=NS(life_cycle_state="PENDING", result_state=None),
            job_parameters=[
                NS(name=n, value=v) for n, v in (job_parameters or {}).items()
            ],
        )
        return NS(run_id=self.next_run)

    def get_run(self, run_id):
        if run_id not in self.runs:
            raise NotFound(f"Run {run_id} does not exist.")
        return self.runs[run_id]

    def cancel_run(self, run_id):
        self.runs[run_id].state = NS(
            life_cycle_state="TERMINATED", result_state="CANCELED"
        )

    def list_runs(self, job_id=None, limit=None):
        return iter(
            sorted(
                (r for r in self.runs.values() if r.job_id == job_id),
                key=lambda r: -r.run_id,
            )
        )


JOBS = [JobSpec("import", "run-import", timeout_ms=90_500, max_concurrency=2)]
SCHEDULES = [ScheduleSpec("nightly", "run-import", "30 6 * * 1-5", "America/Chicago")]


def backend(api=None):
    api = api or Api()
    return DatabricksJobs(api, Factories(), "batten-app", JOBS, SCHEDULES), api


async def test_declare_creates_then_resets_and_maps_the_schedule_to_quartz():
    db, api = backend()
    ids = await db.declare()
    assert set(ids) == {"batten-app.job.import", "batten-app.schedule.nightly"}
    job = api.jobs[ids["batten-app.job.import"]].settings
    assert (job.max_concurrent_runs, job.timeout_seconds) == (2, 691)
    assert job.parameters == {
        "function": "run-import",
        "inputs": "{}",
        "run_key": "",
        "started_by": "",
    }
    cron = api.jobs[ids["batten-app.schedule.nightly"]].settings.schedule
    assert (cron.quartz_cron_expression, cron.timezone_id) == (
        "0 30 6 ? * MON,TUE,WED,THU,FRI",
        "America/Chicago",
    )
    assert cron.pause_status == "UNPAUSED"
    await db.declare()
    assert [c[0] for c in api.calls] == ["create", "create", "reset", "reset"]


async def test_start_is_idempotent_through_the_token_and_passes_parameters():
    db, api = backend()
    await db.declare()
    first = await db.start(JOBS[0], "batch-1", {"file": "a"}, "ada")
    again = await db.start(JOBS[0], "batch-1", {"file": "b"}, "ada")
    other = await db.start(JOBS[0], "batch-2", {}, "ada")
    assert first.run_id == again.run_id != other.run_id
    assert (first.state, first.started_by, first.run_key) == (
        "queued",
        "ada",
        "batch-1",
    )
    (_, _, params), *_ = [c for c in api.calls if c[0] == "run_now"]
    assert params == {
        "function": "run-import",
        "inputs": '{"file":"a"}',
        "run_key": "batch-1",
        "started_by": "ada",
    }
    token = hashlib.sha256(b"batten-app.job.import:batch-1").hexdigest()
    assert token in api.tokens


async def test_undeclared_job_and_oversize_inputs_are_refused_before_any_run():
    db, api = backend()
    with pytest.raises(JobsError, match="unknown_job"):
        await db.start(JOBS[0], "k", {}, "ada")  # not reconciled yet
    await db.declare()
    with pytest.raises(JobsError, match="invalid_request"):
        await db.start(JOBS[0], "k", {"big": "x" * 9000}, "ada")
    assert not [c for c in api.calls if c[0] == "run_now"]


async def test_get_cancel_and_history_stay_inside_the_job():
    db, api = backend()
    ids = await db.declare()
    run = await db.start(JOBS[0], "k", {}, "ada")
    assert (await db.get("import", run.run_id)).state == "queued"
    api.runs[int(run.run_id)].job_id = ids["batten-app.schedule.nightly"]
    assert (
        await db.get("import", run.run_id) is None
    )  # a foreign run is not readable here
    api.runs[int(run.run_id)].job_id = ids["batten-app.job.import"]
    assert (await db.cancel("import", run.run_id)).state == "cancelled"
    assert await db.get("import", "not-a-number") is None
    assert [r.run_id for r in await db.runs("import", 5)] == [run.run_id]
    assert await db.runs("unknown", 5) == []


async def test_pause_resume_and_state_round_trip_through_update():
    db, api = backend()
    await db.declare()
    assert (await db.schedule_state("nightly")).paused is False
    await db.set_paused("nightly", True)
    assert (await db.schedule_state("nightly")).paused is True
    await db.set_paused("nightly", False)
    assert [c for c in api.calls if c[0] == "update"] == [
        ("update", "PAUSED"),
        ("update", "UNPAUSED"),
    ]
    with pytest.raises(JobsError, match="unknown_schedule"):
        await db.set_paused("missing", True)


async def test_client_runs_over_the_databricks_backend():
    db, _ = backend()
    await db.declare()
    jobs = create_jobs(JOBS, SCHEDULES, db, Actor("ada"))
    run = await jobs.job("import").start({"n": 1}, run_key="k")
    assert await run.status() == "queued"
    assert await jobs.schedule("nightly").next_firings(1)


@pytest.mark.parametrize(
    "life,result,expected",
    [
        ("PENDING", "", ("queued", None)),
        ("RUNNING", "", ("running", None)),
        ("TERMINATED", "SUCCESS", ("succeeded", None)),
        ("TERMINATED", "FAILED", ("failed", "run_failed")),
        ("TERMINATED", "TIMEDOUT", ("timed_out", "run_timeout")),
        ("TERMINATED", "CANCELED", ("cancelled", "cancelled")),
        ("TERMINATED", "MAXIMUM_CONCURRENT_RUNS_REACHED", ("failed", "backpressure")),
        ("SKIPPED", "", ("cancelled", "skipped")),
        ("INTERNAL_ERROR", "", ("failed", "platform_error")),
    ],
)
def test_run_state_mapping(life, result, expected):
    assert run_state(life, result) == expected


@pytest.mark.parametrize(
    "when,zone,expected",
    [
        (
            "*/15 9-17 * * 1-5",
            "UTC",
            ("0 0,15,30,45 9,10,11,12,13,14,15,16,17 ? * MON,TUE,WED,THU,FRI", "UTC"),
        ),
        ("0 2 1 * *", "UTC", ("0 0 2 1 * ?", "UTC")),
        ("R/2026-01-01T00:00:00Z/PT15M", "Asia/Tokyo", ("0 0/15 * * * ?", "UTC")),
        ("R/2026-01-01T00:00:00Z/PT6H", "UTC", ("0 0 0/6 * * ?", "UTC")),
    ],
)
def test_to_quartz(when, zone, expected):
    assert to_quartz(when, zone) == expected


@pytest.mark.parametrize(
    "when",
    ["0 0 13 * 5", "R/2026-01-01T00:05:00Z/PT15M", "R/2026-01-01T00:00:00Z/PT90M"],
)
def test_to_quartz_refuses_what_quartz_cannot_say(when):
    with pytest.raises(JobsError, match="unsupported_schedule"):
        to_quartz(when, "UTC")


def test_sdk_factories_use_the_module_the_host_passes():
    made = []

    class Cron:
        def __init__(self, **kw):
            made.append(("cron", kw))

    sdk = NS(
        CronSchedule=Cron,
        PauseStatus=NS(PAUSED="P", UNPAUSED="U"),
        JobParameterDefinition=lambda **kw: kw,
        JobSettings=lambda **kw: kw,
    )
    factories = SdkFactories(sdk, lambda name, fn: (name, fn))
    factories.cron("0 0 * * * ?", "UTC", True)
    assert made == [
        (
            "cron",
            {
                "quartz_cron_expression": "0 0 * * * ?",
                "timezone_id": "UTC",
                "pause_status": "P",
            },
        )
    ]
    assert factories.parameters({"a": "x"}) == [{"name": "a", "default": "x"}]
    assert factories.settings(name="n") == {"name": "n"}
    assert factories.task("n", "f") == ("n", "f")
    assert json.dumps({}) == "{}"


async def test_job_settings_reach_every_job():
    api = Api()
    environments = [
        {"environment_key": "serverless", "spec": {"environment_version": "3"}}
    ]
    db = DatabricksJobs(
        api,
        Factories(),
        "batten-app",
        JOBS,
        SCHEDULES,
        job_settings={"environments": environments, "run_as": {"user_name": "ana"}},
    )
    for job_id in (await db.declare()).values():
        settings = api.jobs[job_id].settings
        assert settings.environments == environments
        assert settings.run_as == {"user_name": "ana"}


@pytest.mark.parametrize(
    "key",
    [
        "name",
        "tasks",
        "parameters",
        "schedule",
        "trigger",
        "continuous",
        "timeout_seconds",
        "max_concurrent_runs",
    ],
)
def test_job_settings_cannot_set_what_the_backend_owns(key):
    with pytest.raises(ValueError):
        DatabricksJobs(Api(), Factories(), "batten-app", JOBS, job_settings={key: 1})


async def test_a_run_read_back_keeps_its_key_and_starter_and_an_unknown_run_is_none():
    db, _ = backend()
    await db.declare()
    started = await db.start(JOBS[0], "batch-9", {}, "ada")
    again = await db.get("import", started.run_id)
    assert (again.run_key, again.started_by) == ("batch-9", "ada")
    listed = await db.runs("import", 5)
    assert [(r.run_key, r.started_by) for r in listed] == [("batch-9", "ada")]
    assert await db.get("import", "999") is None
    assert await db.cancel("import", "999") is None
