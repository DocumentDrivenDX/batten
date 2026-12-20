"""Durable `Store` in one SQLite file (standard library, WAL).

Safe to share between processes on one machine: every write is an immediate transaction,
so a supervisor and a cron-invoked `tick` never claim the same run or insert the same
firing twice. It is not a network database; use it for a local host, not for several hosts.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

from batten.jobs import Claimed, JobsError, JobSpec, RunRecord, ScheduleState

T = TypeVar("T")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, job TEXT NOT NULL, run_key TEXT NOT NULL,
  state TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
  code TEXT, origin TEXT NOT NULL, schedule TEXT, started_by TEXT,
  inputs TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
  UNIQUE (job, run_key));
CREATE INDEX IF NOT EXISTS runs_job ON runs (job, created_at);
CREATE INDEX IF NOT EXISTS runs_schedule ON runs (schedule, created_at);
CREATE INDEX IF NOT EXISTS runs_schedule_key
  ON runs (schedule, run_key) WHERE schedule IS NOT NULL;
CREATE TRIGGER IF NOT EXISTS runs_unique_schedule_key
  BEFORE INSERT ON runs
  WHEN NEW.schedule IS NOT NULL
    AND EXISTS (
      SELECT 1 FROM runs WHERE schedule = NEW.schedule AND run_key = NEW.run_key
    )
  BEGIN
    SELECT RAISE(ABORT, 'UNIQUE constraint failed: runs.schedule, runs.run_key');
  END;
CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY, armed_at TEXT NOT NULL,
  paused INTEGER NOT NULL DEFAULT 0, suspended TEXT);
"""
_COLUMNS = (
    "run_id, job, run_key, state, created_at, started_at, finished_at, code, "
    "origin, schedule, started_by"
)
_OPEN = "state IN ('queued', 'running')"


def _time(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _record(row: Sequence[object]) -> RunRecord:
    run_id, job, key, state, created, started, finished, code, origin, schedule, by = (
        str(v) if v is not None else None for v in row
    )
    assert run_id and job and key and state and created and origin
    return RunRecord(
        run_id,
        job,
        key,
        state,
        datetime.fromisoformat(created),
        origin,
        schedule,
        by,
        _time(started),
        _time(finished),
        code,
    )


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).isoformat()


class SqliteStore:
    def __init__(self, path: Path) -> None:
        self._path, self._ready = path, False

    def _connect(self) -> sqlite3.Connection:
        """Open the file, creating it and its schema on first use, not at construction."""
        if not self._ready:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, isolation_level=None)) as first:
                first.executescript(_SCHEMA)
            self._ready = True
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def _write(self, work: Callable[[sqlite3.Connection], T]) -> T:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                result = work(db)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result

    def _read(self, work: Callable[[sqlite3.Connection], T]) -> T:
        with closing(self._connect()) as db:
            return work(db)

    async def insert_run(
        self,
        spec: JobSpec,
        run_key: str,
        inputs: Mapping[str, object],
        *,
        origin: str,
        schedule: str | None,
        started_by: str | None,
        now: datetime,
    ) -> tuple[RunRecord, bool]:
        def work(db: sqlite3.Connection) -> tuple[RunRecord, bool]:
            row = db.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE job = ? AND run_key = ?",
                (spec.id, run_key),
            ).fetchone()
            if row is None and schedule is not None:
                row = db.execute(
                    f"SELECT {_COLUMNS} FROM runs WHERE schedule = ? AND run_key = ? "
                    "ORDER BY created_at, rowid LIMIT 1",
                    (schedule, run_key),
                ).fetchone()
            if row is not None:
                return _record(row), False
            active = db.execute(
                f"SELECT COUNT(*) FROM runs WHERE job = ? AND {_OPEN}", (spec.id,)
            ).fetchone()[0]
            if spec.max_concurrency is not None and active >= spec.max_concurrency:
                raise JobsError("backpressure", spec.id)
            run_id = uuid.uuid4().hex
            db.execute(
                "INSERT INTO runs (run_id, job, run_key, state, created_at, origin, "
                "schedule, started_by, inputs) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
                (
                    run_id,
                    spec.id,
                    run_key,
                    _stamp(now),
                    origin,
                    schedule,
                    started_by,
                    json.dumps(dict(inputs)),
                ),
            )
            created = db.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return _record(created), True

        return await asyncio.to_thread(self._write, work)

    async def claim(self, limit: int, now: datetime) -> list[Claimed]:
        def work(db: sqlite3.Connection) -> list[Claimed]:
            rows = db.execute(
                f"SELECT {_COLUMNS}, inputs FROM runs WHERE state = 'queued' "
                "ORDER BY created_at, rowid LIMIT ?",
                (limit,),
            ).fetchall()
            claimed = []
            for row in rows:
                db.execute(
                    "UPDATE runs SET state = 'running', started_at = ? WHERE run_id = ?",
                    (_stamp(now), row[0]),
                )
                started = _record((
                    *row[:3],
                    "running",
                    row[4],
                    _stamp(now),
                    *row[6:11],
                ))
                claimed.append(Claimed(started, json.loads(row[11])))
            return claimed

        return await asyncio.to_thread(self._write, work)

    async def finish(
        self, run_id: str, state: str, code: str | None, now: datetime
    ) -> None:
        def work(db: sqlite3.Connection) -> None:
            db.execute(
                "UPDATE runs SET state = ?, code = ?, finished_at = ?, "
                "cancel_requested = 0 WHERE run_id = ? AND state IN ('queued', 'running')",
                (state, code, _stamp(now), run_id),
            )

        await asyncio.to_thread(self._write, work)

    async def get(self, job: str, run_id: str) -> RunRecord | None:
        def work(db: sqlite3.Connection) -> RunRecord | None:
            row = db.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE job = ? AND run_id = ?",
                (job, run_id),
            ).fetchone()
            return None if row is None else _record(row)

        return await asyncio.to_thread(self._read, work)

    async def _listing(self, column: str, value: str, limit: int) -> list[RunRecord]:
        def work(db: sqlite3.Connection) -> list[RunRecord]:
            rows = db.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE {column} = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (value, limit),
            ).fetchall()
            return [_record(row) for row in rows]

        return await asyncio.to_thread(self._read, work)

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]:
        return await self._listing("job", job, limit)

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]:
        return await self._listing("schedule", schedule, limit)

    async def cancel(self, job: str, run_id: str, now: datetime) -> RunRecord | None:
        def work(db: sqlite3.Connection) -> None:
            db.execute(
                "UPDATE runs SET state = 'cancelled', code = 'cancelled', "
                "finished_at = ? WHERE job = ? AND run_id = ? AND state = 'queued'",
                (_stamp(now), job, run_id),
            )
            db.execute(
                "UPDATE runs SET cancel_requested = 1 "
                "WHERE job = ? AND run_id = ? AND state = 'running'",
                (job, run_id),
            )

        await asyncio.to_thread(self._write, work)
        return await self.get(job, run_id)

    async def cancel_requested(self) -> frozenset[str]:
        def work(db: sqlite3.Connection) -> frozenset[str]:
            rows = db.execute(
                "SELECT run_id FROM runs WHERE state = 'running' AND cancel_requested = 1"
            ).fetchall()
            return frozenset(row[0] for row in rows)

        return await asyncio.to_thread(self._read, work)

    async def interrupt_running(self, now: datetime) -> int:
        def work(db: sqlite3.Connection) -> int:
            cursor = db.execute(
                "UPDATE runs SET state = 'failed', code = 'interrupted', "
                "finished_at = ? WHERE state = 'running'",
                (_stamp(now),),
            )
            return cursor.rowcount

        return await asyncio.to_thread(self._write, work)

    async def arm(self, schedule: str, now: datetime) -> datetime:
        def work(db: sqlite3.Connection) -> datetime:
            db.execute(
                "INSERT OR IGNORE INTO schedules (id, armed_at) VALUES (?, ?)",
                (schedule, _stamp(now)),
            )
            row = db.execute(
                "SELECT armed_at FROM schedules WHERE id = ?", (schedule,)
            ).fetchone()
            return datetime.fromisoformat(row[0])

        return await asyncio.to_thread(self._write, work)

    async def schedule_state(self, schedule: str) -> ScheduleState:
        def work(db: sqlite3.Connection) -> ScheduleState:
            row = db.execute(
                "SELECT paused, suspended FROM schedules WHERE id = ?", (schedule,)
            ).fetchone()
            return (
                ScheduleState() if row is None else ScheduleState(bool(row[0]), row[1])
            )

        return await asyncio.to_thread(self._read, work)

    async def set_paused(self, schedule: str, paused: bool) -> None:
        def work(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT INTO schedules (id, armed_at, paused) VALUES (?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET paused = ?, suspended = NULL",
                (schedule, _stamp(datetime.now(UTC)), int(paused), int(paused)),
            )

        await asyncio.to_thread(self._write, work)

    async def suspend(self, schedule: str, reason: str | None) -> None:
        def work(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT INTO schedules (id, armed_at, suspended) VALUES (?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET suspended = ?",
                (schedule, _stamp(datetime.now(UTC)), reason, reason),
            )

        await asyncio.to_thread(self._write, work)


__all__ = ["SqliteStore"]
