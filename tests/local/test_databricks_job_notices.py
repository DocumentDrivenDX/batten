from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import Actor, ExecutionScope
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._scheduler import NOTICE_TEMPLATE
from batten.jobs import JobSpec
from batten.notify import NotifyError
from test_databricks_jobs_deployment import SP, USER
from test_databricks_scheduled_jobs import (
    CHANNELS,
    Notices,
    prepared,
    scheduled,
    start,
)

NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


class Unbuildable(Notices):
    def build_notify(self, scope: ExecutionScope) -> Notices:
        raise ValueError("not a notify error")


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

    scheduler, _, _, store = prepared(deployment, notices=Unbuildable())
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
