"""Scheduled firing deduplication across synthetic job ID upgrades."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from batten.jobs import JobSpec, ScheduleSpec, Supervisor, firing_key
from batten.jobs.memory import MemoryStore
from batten.jobs.sqlite import SqliteStore

T0 = datetime(2026, 1, 5, 12, 0, 0, tzinfo=UTC)
OLD_SCHEMA = """
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, job TEXT NOT NULL, run_key TEXT NOT NULL,
  state TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
  code TEXT, origin TEXT NOT NULL, schedule TEXT, started_by TEXT,
  inputs TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
  UNIQUE (job, run_key));
CREATE INDEX runs_job ON runs (job, created_at);
CREATE INDEX runs_schedule ON runs (schedule, created_at);
CREATE TABLE schedules (
  id TEXT PRIMARY KEY, armed_at TEXT NOT NULL,
  paused INTEGER NOT NULL DEFAULT 0, suspended TEXT);
"""


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Trace:
    def __init__(self) -> None:
        self.ran: list[str] = []

    async def run(self, spec: JobSpec, inputs: object, record: object) -> str | None:
        self.ran.append(spec.function)
        return None


def _store(kind: str, path: Path) -> MemoryStore | SqliteStore:
    return MemoryStore() if kind == "memory" else SqliteStore(path)


def _reopen(
    kind: str, path: Path, current: MemoryStore | SqliteStore
) -> MemoryStore | SqliteStore:
    return current if kind == "memory" else SqliteStore(path)


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
async def test_completed_schedule_only_firing_does_not_replay_after_upgrade(
    kind: str, tmp_path: Path
) -> None:
    path = tmp_path / "jobs.sqlite3"
    store = _store(kind, path)
    schedule = ScheduleSpec("nightly", "run-nightly", "*/10 * * * *", "UTC")
    await store.arm(schedule.id, T0)

    old_spec = JobSpec("run-nightly", "run-nightly")
    key = firing_key("nightly", T0 + timedelta(minutes=10))
    t1 = T0 + timedelta(minutes=10, seconds=5)
    record, created = await store.insert_run(
        old_spec,
        key,
        {},
        origin="schedule",
        schedule="nightly",
        started_by=None,
        now=t1,
    )
    assert created
    await store.claim(1, t1)
    await store.finish(record.run_id, "succeeded", None, t1)

    restarted = _reopen(kind, path, store)
    clock = Clock(T0 + timedelta(minutes=10, seconds=20))
    runner = Trace()
    supervisor = Supervisor(restarted, runner, (), [schedule], clock=clock)
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []
    runs = await restarted.schedule_runs("nightly", 10)
    assert len(runs) == 1 and runs[0].state == "succeeded"

    clock.now = T0 + timedelta(minutes=20, seconds=5)
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == ["run-nightly"]
    assert len(await restarted.schedule_runs("nightly", 10)) == 2


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
async def test_catch_up_latest_and_interrupted_schedule_firing_do_not_replay_after_upgrade(
    kind: str, tmp_path: Path
) -> None:
    path = tmp_path / "jobs.sqlite3"
    store = _store(kind, path)
    schedule = ScheduleSpec(
        "nightly", "run-nightly", "*/10 * * * *", "UTC", catch_up="latest"
    )
    await store.arm(schedule.id, T0)

    old_spec = JobSpec("run-nightly", "run-nightly")
    key = firing_key("nightly", T0 + timedelta(minutes=10))
    t1 = T0 + timedelta(minutes=10, seconds=5)
    await store.insert_run(
        old_spec,
        key,
        {},
        origin="schedule",
        schedule="nightly",
        started_by=None,
        now=t1,
    )
    await store.claim(1, t1)

    restarted = _reopen(kind, path, store)
    clock = Clock(T0 + timedelta(minutes=15))
    runner = Trace()
    supervisor = Supervisor(restarted, runner, (), [schedule], clock=clock)
    assert len(await supervisor.recover()) == 1
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []
    runs = await restarted.schedule_runs("nightly", 10)
    assert len(runs) == 1 and (runs[0].state, runs[0].code) == ("failed", "interrupted")


async def test_upgrading_existing_sqlite_db_without_schedule_key_index_deduplicates(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.sqlite3"
    key = firing_key("nightly", T0 + timedelta(minutes=10))
    stamped = (T0 + timedelta(minutes=10, seconds=5)).isoformat()
    db = sqlite3.connect(path)
    try:
        db.executescript(OLD_SCHEMA)
        db.execute(
            "INSERT INTO schedules (id, armed_at) VALUES (?, ?)",
            ("nightly", T0.isoformat()),
        )
        db.execute(
            "INSERT INTO runs (run_id, job, run_key, state, created_at, started_at, "
            "finished_at, origin, schedule, inputs) "
            "VALUES (?, ?, ?, 'succeeded', ?, ?, ?, 'schedule', 'nightly', '{}')",
            ("old-run-1", "run-nightly", key, stamped, stamped, stamped),
        )
        db.commit()
    finally:
        db.close()

    store = SqliteStore(path)
    schedule = ScheduleSpec("nightly", "run-nightly", "*/10 * * * *", "UTC")
    clock = Clock(T0 + timedelta(minutes=10, seconds=20))
    runner = Trace()
    supervisor = Supervisor(store, runner, (), [schedule], clock=clock)
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []
    runs = await store.schedule_runs("nightly", 10)
    assert len(runs) == 1
    existing, created = await store.insert_run(
        JobSpec("schedule:nightly", "run-nightly"),
        key,
        {},
        origin="schedule",
        schedule="nightly",
        started_by=None,
        now=clock(),
    )
    assert not created and existing.run_id == "old-run-1"


def _seed_legacy(path: Path, rows: list[tuple[str, str, str, str]]) -> None:
    db = sqlite3.connect(path)
    try:
        db.executescript(OLD_SCHEMA)
        db.execute(
            "INSERT INTO schedules (id, armed_at) VALUES (?, ?)",
            ("nightly", T0.isoformat()),
        )
        db.executemany(
            "INSERT INTO runs (run_id, job, run_key, state, created_at, started_at, "
            "finished_at, origin, schedule, inputs) "
            "VALUES (?, ?, ?, 'succeeded', ?, ?, ?, 'schedule', 'nightly', '{}')",
            [(rid, job_id, key, at, at, at) for rid, job_id, key, at in rows],
        )
        db.commit()
    finally:
        db.close()


async def test_upgrading_existing_sqlite_db_with_duplicate_schedule_firings_preserves_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-dups.sqlite3"
    key = firing_key("nightly", T0 + timedelta(minutes=10))
    first_at = (T0 + timedelta(minutes=10, seconds=5)).isoformat()
    second_at = (T0 + timedelta(minutes=10, seconds=6)).isoformat()
    _seed_legacy(
        path,
        [
            ("old-run-1", "run-nightly", key, first_at),
            ("old-run-2", "import", key, second_at),
        ],
    )

    store = SqliteStore(path)
    schedule = ScheduleSpec("nightly", "run-nightly", "*/10 * * * *", "UTC")
    clock = Clock(T0 + timedelta(minutes=10, seconds=20))
    runner = Trace()
    supervisor = Supervisor(store, runner, (), [schedule], clock=clock)
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == []

    retried = SqliteStore(path)
    runs = await retried.schedule_runs("nightly", 10)
    assert len(runs) == 2
    assert {r.run_id for r in runs} == {"old-run-1", "old-run-2"}
    assert [r.run_id for r in await store.runs("run-nightly", 10)] == ["old-run-1"]
    assert [r.run_id for r in await store.runs("import", 10)] == ["old-run-2"]

    existing, created = await store.insert_run(
        JobSpec("schedule:nightly", "run-nightly"),
        key,
        {},
        origin="schedule",
        schedule="nightly",
        started_by=None,
        now=clock(),
    )
    assert not created and existing.run_id == "old-run-1"
    assert len(await store.schedule_runs("nightly", 10)) == 2

    clock.now = T0 + timedelta(minutes=20, seconds=5)
    await supervisor.tick()
    await supervisor.drain()
    assert runner.ran == ["run-nightly"]
    assert len(await store.schedule_runs("nightly", 10)) == 3

    next_key = firing_key("nightly", T0 + timedelta(minutes=20))
    check = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            check.execute(
                "INSERT INTO runs (run_id, job, run_key, state, created_at, origin, "
                "schedule, inputs) VALUES (?, ?, ?, 'queued', ?, 'schedule', 'nightly', '{}')",
                ("dup-new", "other-job", next_key, clock().isoformat()),
            )
    finally:
        check.close()
