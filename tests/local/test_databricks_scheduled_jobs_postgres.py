from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from batten.hosting.databricks import _deployment
from hosted_fixtures import lakebase_fake
from job_store_support import Make, jobs_database, make_jobs
from test_databricks_scheduled_jobs import prepared, scheduled

__all__ = ["jobs_database", "lakebase_fake", "make_jobs"]

pytestmark = pytest.mark.integration
BEFORE = datetime(2026, 1, 5, 1, 59, 50, tzinfo=UTC)


class Time:
    def __init__(self) -> None:
        self.now = BEFORE

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


async def test_a_schedule_fires_once_a_killed_run_is_interrupted_and_a_second_process_adds_none(
    tmp_path: Path, make_jobs: Make
) -> None:
    deployment = scheduled(tmp_path)[0]
    clock = Time()
    first_store, second_store = make_jobs(), make_jobs()
    first, host, _, _ = prepared(
        deployment, "succeeded", None, store=first_store, clock=clock
    )
    await first.supervisor.tick()
    clock.now = datetime(2026, 1, 5, 2, 0, 5, tzinfo=UTC)
    await first.supervisor.tick()
    await first.supervisor.drain()
    [fired] = await first_store.schedule_runs("nightly", 10)
    assert (fired.run_key, fired.state) == (
        "schedule:nightly:20260105T020000Z",
        "succeeded",
    )

    clock.now += timedelta(days=1)
    host.gate = asyncio.Event()
    await first.supervisor.tick()
    await asyncio.sleep(0.05)
    assert [r.state for r in await first_store.schedule_runs("nightly", 10)] == [
        "running",
        "succeeded",
    ]
    first.supervisor.abandon()
    await asyncio.sleep(0)

    second, other, _, _ = prepared(deployment, store=second_store, clock=clock)
    await second.recover()
    await second.supervisor.tick()
    await second.supervisor.drain()
    states = [
        (r.state, r.code) for r in await second_store.schedule_runs("nightly", 10)
    ]
    assert states == [("failed", "interrupted"), ("succeeded", None)]
    assert other.invoked == []
