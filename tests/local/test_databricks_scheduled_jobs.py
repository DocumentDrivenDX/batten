from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.contracts import Actor, ExecutionScope, OperationCall, OperationOutcome
from batten.hosting.databricks import _composition, _deployment
from batten.hosting.databricks import _scheduler as _scheduler_module
from batten.hosting.databricks.__main__ import definitions_command, job_command
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._jobs_plan import SCHEDULER_PROVIDER
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._scheduler import NOTICE_TEMPLATE, Scheduler, scheduling
from batten.hosting.databricks._stores_binding import (
    StoresPlan,
    check_declared,
    stores_plan,
)
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.jobs import Clock, JobSpec, Store, StoreBackend
from batten.jobs.memory import MemoryStore
from batten.notify import NotifyError
from test_databricks_jobs_deployment import JOBS, SP, USER, build, identities

STORES = {
    "schema": "batten_store",
    "components": ["jobs"],
    "sharesApplicationData": True,
}
SCHEDULED = {key: value for key, value in JOBS.items() if key != "prefix"}
CHANNELS = [{"id": "ops", "kind": "email", "templates": [NOTICE_TEMPLATE]}]
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


def scheduled(
    tmp_path: Path, more: Mapping[str, object] | None = None, stores: object = STORES
) -> tuple[Deployment, Path, Path, str]:
    archive, directory, approval = build(
        tmp_path, {**SCHEDULED, **(more or {})}, identities(), {"stores": stores}
    )
    return load(directory, archive, approval), archive, directory, approval


def test_jobs_bound_to_the_store_name_no_databricks_job(tmp_path: Path) -> None:
    deployment, _, directory, _ = scheduled(
        tmp_path, {"concurrency": 2, "alert_to": [USER], "max_seconds": 600}
    )
    plan = deployment.jobs
    assert plan is not None and plan.scheduled
    assert (plan.prefix, plan.run_as, plan.concurrency, plan.alert_to) == (
        None,
        SP,
        2,
        (USER,),
    )
    assert plan.max_seconds == 600
    assert deployment.job_config.max_concurrency == 2
    assert SCHEDULER_PROVIDER in (directory / "host.umf.json").read_text()


def test_a_binding_without_options_runs_one_at_a_time_and_alerts_no_one(
    tmp_path: Path,
) -> None:
    plan = scheduled(tmp_path)[0].jobs
    assert plan is not None
    assert (plan.concurrency, plan.alert_to, plan.max_seconds) == (1, (), None)


@pytest.mark.parametrize(
    "more",
    [
        {"concurrency": 0},
        {"concurrency": True},
        {"concurrency": "2"},
        {"alert_to": USER},
        {"alert_to": ["user:nobody@example.org"]},
        {"alert_to": [USER, USER]},
        {"max_seconds": 5},
    ],
)
def test_the_scheduler_options_are_checked(
    tmp_path: Path, more: Mapping[str, object]
) -> None:
    with pytest.raises(ValueError, match="unsupported jobs binding"):
        scheduled(tmp_path, more)


def test_a_jobs_file_without_a_prefix_needs_the_jobs_component(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="need the stores binding to list jobs"):
        scheduled(tmp_path, stores={**STORES, "components": ["audit"]})
    (tmp_path / "none").mkdir()
    with pytest.raises(ValueError, match="need the stores binding to list jobs"):
        build(tmp_path / "none", SCHEDULED, identities())


def test_a_prefix_with_the_scheduler_options_is_refused_at_preparation(
    tmp_path: Path,
) -> None:
    for more in ({"concurrency": 2}, {"alert_to": [USER]}):
        with pytest.raises(ValueError, match="only for a jobs file without prefix"):
            build(tmp_path, {**JOBS, **more}, identities(), {"stores": STORES})


async def test_two_channels_declaring_the_notice_template_are_refused(
    tmp_path: Path,
) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER]})[0]
    twice = [*CHANNELS, {"id": "chat", "kind": "chat", "templates": [NOTICE_TEMPLATE]}]
    with pytest.raises(ValueError, match="more than one channel"):
        replace(deployment, settings={**deployment.settings, "channels": twice})


async def test_the_scheduler_leaves_the_stage_gate_the_request_host_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bound: list[object] = []
    built = SimpleNamespace(
        execution=object(),
        capabilities=SimpleNamespace(permissions=SimpleNamespace(stage_status=1)),
    )

    async def compose(*_: object) -> SimpleNamespace:
        return built

    monkeypatch.setattr(_composition, "compose_capabilities", compose)
    monkeypatch.setattr(_composition, "bind_staging", lambda *a: bound.append(a))
    deployment = replace(
        scheduled(tmp_path)[0], settings={"channels": CHANNELS}, hooks=("x",)
    )
    ready = cast("Any", SimpleNamespace(messaging=None))
    args = (deployment, ready, cast("Any", None), cast("Any", None), cast("Any", None))
    await _composition.hosted_composition(*args, stage=False)
    assert bound == []
    await _composition.hosted_composition(*args)
    assert len(bound) == 1


def test_check_declared_refuses_scheduled_jobs_without_the_component() -> None:
    with pytest.raises(ValueError, match="need the stores binding to list jobs"):
        check_declared(set(), None, scheduled=True)
    with pytest.raises(ValueError, match="need the stores binding to list jobs"):
        check_declared(set(), stores_plan([], {}, ""), scheduled=True)
    plan = StoresPlan("batten_store", ("audit",))
    with pytest.raises(ValueError, match="need the stores binding to list jobs"):
        check_declared(set(), plan, scheduled=True)
    plan = StoresPlan("batten_store", ("audit", "jobs"))
    assert check_declared(set(), plan, scheduled=True) is plan


def test_the_databricks_job_commands_refuse_jobs_the_host_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, archive, directory, approval = scheduled(tmp_path)
    monkeypatch.setenv("BATTEN_ENVIRONMENT_SHA256", approval)
    monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", "postgres:example/app")
    monkeypatch.setenv("BATTEN_AUDIT_DIRECTORY", str(tmp_path / "audit"))
    code = job_command([
        str(archive),
        str(directory),
        "--function",
        "submit",
        "--run-key",
        "k",
    ])
    assert code == 2
    assert "the host runs these jobs itself" in capsys.readouterr().err
    template = tmp_path / "template.json"
    template.write_text("{}")
    monkeypatch.setattr(
        _deployment, "installed", lambda: _deployment.locked(_deployment.OPERATOR)
    )
    code = definitions_command([
        str(archive),
        str(directory),
        "--task-template",
        str(template),
        "--bundle-path",
        "/v/app.bab",
        "--deployment-path",
        "/v/deploy",
    ])
    assert code == 2
    assert "no Databricks jobs to define" in capsys.readouterr().err


class Notices:
    def __init__(
        self, fail: bool = False, refuse: Mapping[str, Exception] | None = None
    ) -> None:
        self.sent: list[tuple[str, str, Mapping[str, object], str]] = []
        self.fail, self.refuse = fail, refuse or {}

    def build_notify(self, scope: ExecutionScope) -> Notices:
        assert scope.principal.kind == "batch"
        return self

    def channel(self, name: str) -> Notices:
        assert name == "ops"
        return self

    async def send(
        self, recipient: str, template: str, values: Mapping[str, object], *, key: str
    ) -> None:
        if recipient in self.refuse:
            raise self.refuse[recipient]
        if self.fail:
            raise NotifyError("permission_denied", "notify")
        self.sent.append((recipient, template, values, key))


class Host:
    def __init__(self, deployment: Deployment, status: str, code: str | None) -> None:
        self.config = deployment.job_config
        self.services = SimpleNamespace(monotonic=lambda: 100.0)
        self.status, self.code = status, code
        self.invoked: list[OperationCall] = []
        self.gate: asyncio.Event | None = None
        self.open = 0

    async def open_scope(
        self, actor: Actor, request_id: str, **_: object
    ) -> ExecutionScope:
        self.open += 1
        return ExecutionScope(
            self.config.artifact, actor, request_id, 130.0, f"lease-{self.open}"
        )

    async def close_scope(self, scope: ExecutionScope) -> None:
        self.open -= 1

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.invoked.append(call)
        if self.gate is not None:
            await self.gate.wait()
        return OperationOutcome(self.status, call.key or "", {}, self.code)


def prepared(
    deployment: Deployment,
    status: str = "failed",
    code: str | None = "boom",
    notices: Notices | None = None,
    channels: object = CHANNELS,
    store: Store | None = None,
    clock: Clock | None = None,
) -> tuple[Scheduler, Host, Notices, Store]:
    deployment = replace(
        deployment, settings={**deployment.settings, "channels": channels}
    )
    plan = deployment.jobs
    assert plan is not None
    store = MemoryStore() if store is None else store
    host, notices = Host(deployment, status, code), notices or Notices()
    identity = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    scheduler = Scheduler(
        deployment,
        plan,
        cast("Any", host),
        identity,
        cast("Any", notices),
        store,
        clock,
    )
    return scheduler, host, notices, store


async def start(deployment: Deployment, scheduler: Scheduler, store: Store) -> str:
    assert deployment.jobs is not None
    spec = deployment.jobs.jobs[0]
    record = await StoreBackend(store).start(spec, "once", {"n": 1}, "user:a")
    await scheduler.supervisor.tick()
    return record.run_id


async def test_a_failed_run_notifies_each_alert_recipient_once(tmp_path: Path) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER]})[0]
    scheduler, host, notices, store = prepared(deployment)
    run_id = await start(deployment, scheduler, store)
    await scheduler.supervisor.drain()
    assert [c.operation for c in host.invoked] == ["submit"]
    assert host.invoked[0].actor == Actor(
        SP, session=host.invoked[0].actor.session, kind="batch"
    )
    assert notices.sent == [
        (
            USER,
            NOTICE_TEMPLATE,
            {"job": "import", "run": run_id, "state": "failed", "code": "boom"},
            f"job-failed:{run_id}",
        )
    ]
    assert host.open == 0


async def test_a_run_that_succeeds_sends_nothing(tmp_path: Path) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER]})[0]
    scheduler, _, notices, store = prepared(deployment, "succeeded", None)
    await start(deployment, scheduler, store)
    await scheduler.supervisor.drain()
    assert notices.sent == []


@pytest.mark.parametrize(
    "more,channels",
    [
        ({}, CHANNELS),
        ({"alert_to": [USER]}, []),
        (
            {"alert_to": [USER]},
            [{"id": "ops", "kind": "email", "templates": ["other"]}],
        ),
    ],
)
async def test_without_recipients_or_a_notice_template_nothing_is_sent(
    tmp_path: Path, more: Mapping[str, object], channels: list[dict[str, Any]]
) -> None:
    deployment = scheduled(tmp_path, more)[0]
    scheduler, _, notices, store = prepared(deployment, channels=channels)
    await start(deployment, scheduler, store)
    await scheduler.supervisor.drain()
    assert notices.sent == []


async def test_a_notice_the_channel_refuses_does_not_stop_the_scheduler(
    tmp_path: Path,
) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER]})[0]
    scheduler, _, notices, store = prepared(deployment, notices=Notices(fail=True))
    run_id = await start(deployment, scheduler, store)
    await scheduler.supervisor.drain()
    found = await store.get("import", run_id)
    assert found is not None and (found.state, found.code) == ("failed", "boom")
    assert notices.sent == []


async def test_a_channel_failure_of_any_kind_does_not_stop_start_time_recovery(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER, SP]})[0]
    notices = Notices(refuse={USER: ValueError("not a notify error")})
    scheduler, _, _, store = prepared(deployment, notices=notices)
    record, _ = await store.insert_run(
        JobSpec("import", "submit"),
        "left",
        {},
        origin="api",
        schedule=None,
        started_by=None,
        now=NOW,
    )
    await store.claim(1, NOW)
    with caplog.at_level("WARNING"):
        await scheduler.recover()
    assert [sent[0] for sent in notices.sent] == [SP]
    assert "was not sent" in caplog.text
    found = await store.get("import", record.run_id)
    assert found is not None and found.code == "interrupted"

    broken = Notices()

    def refuse(scope: ExecutionScope) -> Notices:
        raise ValueError("not a notify error")

    broken.build_notify = refuse  # type: ignore[method-assign] # a stand-in that fails to build
    scheduler, _, _, store = prepared(deployment, notices=broken)
    await store.insert_run(
        JobSpec("import", "submit"),
        "left",
        {},
        origin="api",
        schedule=None,
        started_by=None,
        now=NOW,
    )
    await store.claim(1, NOW)
    await scheduler.recover()


async def test_a_refused_recipient_does_not_skip_the_ones_after_it(
    tmp_path: Path,
) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER, SP]})[0]
    notices = Notices(refuse={USER: NotifyError("recipient_refused", "ops")})
    scheduler, host, _, store = prepared(deployment, notices=notices)
    run_id = await start(deployment, scheduler, store)
    await scheduler.supervisor.drain()
    assert [sent[0] for sent in notices.sent] == [SP]
    assert host.open == 0
    notices.refuse = {USER: RuntimeError("down")}
    await store.insert_run(
        JobSpec("import", "submit"),
        "again",
        {},
        origin="api",
        schedule=None,
        started_by=None,
        now=NOW,
    )
    await scheduler.supervisor.tick()
    await scheduler.supervisor.drain()
    assert [sent[0] for sent in notices.sent] == [SP, SP]
    assert run_id


async def test_runs_an_earlier_process_left_running_are_interrupted_and_reported(
    tmp_path: Path,
) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER]})[0]
    scheduler, host, notices, store = prepared(deployment)
    spec = JobSpec("import", "submit")
    record, _ = await store.insert_run(
        spec, "left", {}, origin="api", schedule=None, started_by=None, now=NOW
    )
    await store.claim(1, NOW + timedelta(seconds=1))
    await scheduler.recover()
    found = await store.get("import", record.run_id)
    assert found is not None and (found.state, found.code) == ("failed", "interrupted")
    assert notices.sent == [
        (
            USER,
            NOTICE_TEMPLATE,
            {
                "job": "import",
                "run": record.run_id,
                "state": "interrupted",
                "code": "interrupted",
            },
            f"job-failed:{record.run_id}",
        )
    ]
    assert host.invoked == []


async def test_a_stop_that_cannot_drain_leaves_the_run_to_be_interrupted(
    tmp_path: Path,
) -> None:
    deployment = scheduled(tmp_path, {"alert_to": [USER]})[0]
    scheduler, host, notices, store = prepared(deployment)
    host.gate = asyncio.Event()
    run_id = await start(deployment, scheduler, store)
    await asyncio.sleep(0)
    task = asyncio.create_task(asyncio.sleep(3600))
    await scheduler.stop(task, 0.01)
    await asyncio.sleep(0)
    found = await store.get("import", run_id)
    assert found is not None and found.state == "running"
    assert notices.sent == []
    assert await scheduler.supervisor.recover() == [run_id]


async def test_the_scheduler_composes_its_host_without_rebinding_the_stage_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    class Stop(Exception):
        pass

    def job_host(*args: object, stage: bool = True) -> object:
        seen.append(stage)
        raise Stop

    monkeypatch.setattr(_scheduler_module, "job_host", job_host)
    deployment = scheduled(tmp_path)[0]
    identity = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    family = cast("Any", SimpleNamespace(source=None, scope="app"))
    with pytest.raises(Stop):
        async with scheduling(
            deployment, identity, cast("Any", None), cast("Any", None), None, family
        ):
            pass
    assert seen == [False]


async def test_the_scheduler_does_nothing_for_jobs_bound_to_databricks(
    tmp_path: Path,
) -> None:
    archive, directory, approval = build(tmp_path, JOBS, identities())
    deployment = load(directory, archive, approval)
    identity = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    async with scheduling(
        deployment, identity, cast("Any", None), cast("Any", None), None, None
    ) as found:
        assert found is None
