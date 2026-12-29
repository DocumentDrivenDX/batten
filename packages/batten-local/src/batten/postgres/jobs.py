from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, LiteralString, TypeVar

from batten.jobs import Claimed, JobsError, JobSpec, RunRecord, ScheduleState
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    StoreUnavailable,
    database_now,
)
from psycopg import AsyncCursor, sql

T = TypeVar("T")
LEASE = timedelta(seconds=60)
RUNS = (
    "CREATE TABLE {schema}.job_runs ("
    ' application text COLLATE "C" NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,'
    ' run_id text COLLATE "C" NOT NULL, job text COLLATE "C" NOT NULL,'
    ' run_key text COLLATE "C" NOT NULL,'
    " state text NOT NULL CHECK (state IN"
    " ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'timed_out')),"
    " created_at timestamptz NOT NULL, started_at timestamptz, finished_at timestamptz,"
    ' code text, origin text NOT NULL, schedule text COLLATE "C", started_by text,'
    " inputs jsonb NOT NULL, cancel_requested boolean NOT NULL DEFAULT false,"
    " instance text, heartbeat_at timestamptz,"
    " PRIMARY KEY (application, run_id), UNIQUE (application, job, run_key))"
)
SCHEDULE_KEY = (
    "CREATE UNIQUE INDEX job_runs_schedule_key"
    " ON {schema}.job_runs (application, schedule, run_key) WHERE schedule IS NOT NULL"
)
QUEUE = (
    "CREATE INDEX job_runs_queue ON {schema}.job_runs (application, created_at, seq)"
    " WHERE state = 'queued'"
)
BY_JOB = (
    "CREATE INDEX job_runs_job ON {schema}.job_runs (application, job, created_at, seq)"
)
BY_SCHEDULE = (
    "CREATE INDEX job_runs_schedule"
    " ON {schema}.job_runs (application, schedule, created_at, seq)"
    " WHERE schedule IS NOT NULL"
)
SCHEDULES = (
    "CREATE TABLE {schema}.job_schedules ("
    ' application text COLLATE "C" NOT NULL, id text COLLATE "C" NOT NULL,'
    " armed_at timestamptz NOT NULL, paused boolean NOT NULL DEFAULT false,"
    " suspended text, PRIMARY KEY (application, id))"
)
COMPONENT = Component(
    "jobs",
    (
        Migration(
            1,
            (RUNS, SCHEDULE_KEY, QUEUE, BY_JOB, BY_SCHEDULE, SCHEDULES),
            (
                Grant("job_runs", ("SELECT", "INSERT", "UPDATE")),
                Grant("job_schedules", ("SELECT", "INSERT", "UPDATE")),
            ),
            additive=True,
        ),
    ),
)

LOCK: LiteralString = (
    "SELECT pg_advisory_xact_lock(hashtextextended('batten.job_runs/' || %s, 0))"
)
COLUMNS: LiteralString = (
    "run_id, job, run_key, state, created_at, started_at, finished_at, code,"
    " origin, schedule, started_by"
)
BY_KEY: LiteralString = (
    "SELECT " + COLUMNS + " FROM {}.job_runs"
    " WHERE application = %s AND job = %s AND run_key = %s"
)
BY_FIRING: LiteralString = (
    "SELECT " + COLUMNS + " FROM {}.job_runs"
    " WHERE application = %s AND schedule = %s AND run_key = %s"
    " ORDER BY created_at, seq LIMIT 1"
)
OPEN: LiteralString = (
    "SELECT count(*) FROM {}.job_runs"
    " WHERE application = %s AND job = %s AND state IN ('queued', 'running')"
)
INSERT: LiteralString = (
    "INSERT INTO {}.job_runs (application, run_id, job, run_key, state, created_at,"
    " origin, schedule, started_by, inputs)"
    " VALUES (%s, %s, %s, %s, 'queued', %s, %s, %s, %s, %s::jsonb)"
    " RETURNING " + COLUMNS
)
CLAIM: LiteralString = (
    "WITH picked AS (SELECT run_id AS picked_id FROM {0}.job_runs"
    " WHERE application = %s AND state = 'queued' ORDER BY created_at, seq"
    " LIMIT %s FOR UPDATE SKIP LOCKED)"
    " UPDATE {0}.job_runs SET state = 'running', started_at = %s,"
    " instance = %s, heartbeat_at = %s FROM picked"
    " WHERE application = %s AND run_id = picked_id"
    " RETURNING created_at, seq, " + COLUMNS + ", inputs"
)
FINISH: LiteralString = (
    "UPDATE {}.job_runs SET state = %s, code = %s, finished_at = %s,"
    " cancel_requested = false"
    " WHERE application = %s AND run_id = %s AND state IN ('queued', 'running')"
)
GET: LiteralString = (
    "SELECT " + COLUMNS + " FROM {}.job_runs"
    " WHERE application = %s AND job = %s AND run_id = %s"
)
LISTING: LiteralString = (
    "SELECT " + COLUMNS + " FROM {0}.job_runs"
    " WHERE application = %s AND {1} = %s ORDER BY created_at DESC, seq DESC"
    " LIMIT %s"
)
CANCEL_QUEUED: LiteralString = (
    "UPDATE {}.job_runs SET state = 'cancelled', code = 'cancelled', finished_at = %s"
    " WHERE application = %s AND job = %s AND run_id = %s AND state = 'queued'"
)
CANCEL_RUNNING: LiteralString = (
    "UPDATE {}.job_runs SET cancel_requested = true"
    " WHERE application = %s AND job = %s AND run_id = %s AND state = 'running'"
)
BEAT: LiteralString = (
    "UPDATE {}.job_runs SET heartbeat_at = %s"
    " WHERE application = %s AND instance = %s AND state = 'running'"
)
FLAGGED: LiteralString = (
    "SELECT run_id FROM {}.job_runs"
    " WHERE application = %s AND state = 'running' AND cancel_requested"
)
INTERRUPT: LiteralString = (
    "UPDATE {}.job_runs SET state = 'failed', code = 'interrupted', finished_at = %s,"
    " cancel_requested = false"
    " WHERE application = %s AND state = 'running'"
    " AND (heartbeat_at IS NULL OR heartbeat_at < %s)"
    " RETURNING created_at, seq, run_id"
)
ARM: LiteralString = (
    "INSERT INTO {}.job_schedules (application, id, armed_at) VALUES (%s, %s, %s)"
    " ON CONFLICT (application, id) DO NOTHING"
)
ARMED: LiteralString = (
    "SELECT armed_at FROM {}.job_schedules WHERE application = %s AND id = %s"
)
STATE: LiteralString = (
    "SELECT paused, suspended FROM {}.job_schedules WHERE application = %s AND id = %s"
)
PAUSE: LiteralString = (
    "INSERT INTO {}.job_schedules (application, id, armed_at, paused)"
    " VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (application, id) DO UPDATE SET paused = EXCLUDED.paused,"
    " suspended = NULL"
)
SUSPEND: LiteralString = (
    "INSERT INTO {}.job_schedules (application, id, armed_at, suspended)"
    " VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (application, id) DO UPDATE SET suspended = EXCLUDED.suspended"
)

__all__ = ["COMPONENT", "PostgresJobs"]


def _record(row: Sequence[Any]) -> RunRecord:
    run_id, job, key, state, created, started, finished, code, origin, schedule, by = (
        row
    )
    return RunRecord(
        run_id,
        job,
        key,
        state,
        created.astimezone(UTC),
        origin,
        schedule,
        by,
        None if started is None else started.astimezone(UTC),
        None if finished is None else finished.astimezone(UTC),
        code,
    )


class PostgresJobs:
    durable: ClassVar[bool] = True

    def __init__(
        self,
        source: ConnectionSource,
        application: str,
        *,
        instance: str | None = None,
        lease: timedelta = LEASE,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._source, self._application = source, application
        self._instance = instance or uuid.uuid4().hex
        self._lease, self._clock = lease, clock

    def _q(self, text: LiteralString, *names: str) -> sql.Composed:
        schema = sql.Identifier(self._source.settings.schema)
        return sql.SQL(text).format(schema, *(sql.Identifier(n) for n in names))

    async def _run(self, work: Callable[[AsyncCursor[Any]], Awaitable[T]]) -> T:
        try:
            return await self._source.run(work)
        except StoreUnavailable:
            raise JobsError("capability_unavailable", "jobs") from None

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
        application, run_id = self._application, uuid.uuid4().hex
        body = json.dumps(dict(inputs))

        async def work(cur: AsyncCursor[Any]) -> tuple[RunRecord, bool]:
            await cur.execute(LOCK, (application,))
            await cur.execute(self._q(BY_KEY), (application, spec.id, run_key))
            row = await cur.fetchone()
            if row is None and schedule is not None:
                await cur.execute(self._q(BY_FIRING), (application, schedule, run_key))
                row = await cur.fetchone()
            if row is not None:
                return _record(row), False
            await cur.execute(self._q(OPEN), (application, spec.id))
            active = await cur.fetchone()
            if (
                spec.max_concurrency is not None
                and active is not None
                and active[0] >= spec.max_concurrency
            ):
                raise JobsError("backpressure", spec.id)
            await cur.execute(
                self._q(INSERT),
                (
                    application,
                    run_id,
                    spec.id,
                    run_key,
                    now,
                    origin,
                    schedule,
                    started_by,
                    body,
                ),
            )
            created = await cur.fetchone()
            if created is None:
                raise StoreUnavailable
            return _record(created), True

        return await self._run(work)

    async def claim(self, limit: int, now: datetime) -> list[Claimed]:
        application, instance = self._application, self._instance

        async def work(cur: AsyncCursor[Any]) -> list[Claimed]:
            beat = await database_now(cur, self._clock)
            await cur.execute(
                self._q(CLAIM),
                (application, limit, now, instance, beat, application),
            )
            rows = await cur.fetchall()
            return [
                Claimed(_record(row[2:13]), row[13])
                for row in sorted(rows, key=lambda r: (r[0], r[1]))
            ]

        return await self._run(work)

    async def finish(
        self, run_id: str, state: str, code: str | None, now: datetime
    ) -> None:
        async def work(cur: AsyncCursor[Any]) -> None:
            await cur.execute(
                self._q(FINISH), (state, code, now, self._application, run_id)
            )

        await self._run(work)

    async def get(self, job: str, run_id: str) -> RunRecord | None:
        async def work(cur: AsyncCursor[Any]) -> RunRecord | None:
            await cur.execute(self._q(GET), (self._application, job, run_id))
            row = await cur.fetchone()
            return None if row is None else _record(row)

        return await self._run(work)

    async def _listing(self, column: str, value: str, limit: int) -> list[RunRecord]:
        async def work(cur: AsyncCursor[Any]) -> list[RunRecord]:
            await cur.execute(
                self._q(LISTING, column), (self._application, value, limit)
            )
            return [_record(row) for row in await cur.fetchall()]

        return await self._run(work)

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]:
        return await self._listing("job", job, limit)

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]:
        return await self._listing("schedule", schedule, limit)

    async def cancel(self, job: str, run_id: str, now: datetime) -> RunRecord | None:
        async def work(cur: AsyncCursor[Any]) -> None:
            ids = (self._application, job, run_id)
            await cur.execute(self._q(CANCEL_QUEUED), (now, *ids))
            await cur.execute(self._q(CANCEL_RUNNING), ids)

        await self._run(work)
        return await self.get(job, run_id)

    async def interrupt_running(self, now: datetime) -> list[str]:
        async def work(cur: AsyncCursor[Any]) -> list[str]:
            cutoff = await database_now(cur, self._clock) - self._lease
            await cur.execute(self._q(INTERRUPT), (now, self._application, cutoff))
            return [row[2] for row in sorted(await cur.fetchall())]

        return await self._run(work)

    async def cancel_requested(self) -> frozenset[str]:
        async def work(cur: AsyncCursor[Any]) -> frozenset[str]:
            beat = await database_now(cur, self._clock)
            await cur.execute(self._q(BEAT), (beat, self._application, self._instance))
            await cur.execute(self._q(FLAGGED), (self._application,))
            return frozenset(row[0] for row in await cur.fetchall())

        return await self._run(work)

    async def arm(self, schedule: str, now: datetime) -> datetime:
        async def work(cur: AsyncCursor[Any]) -> datetime:
            await cur.execute(self._q(ARM), (self._application, schedule, now))
            await cur.execute(self._q(ARMED), (self._application, schedule))
            row = await cur.fetchone()
            if row is None:
                raise StoreUnavailable
            armed: datetime = row[0]
            return armed.astimezone(UTC)

        return await self._run(work)

    async def schedule_state(self, schedule: str) -> ScheduleState:
        async def work(cur: AsyncCursor[Any]) -> ScheduleState:
            await cur.execute(self._q(STATE), (self._application, schedule))
            row = await cur.fetchone()
            return ScheduleState() if row is None else ScheduleState(row[0], row[1])

        return await self._run(work)

    async def set_paused(self, schedule: str, paused: bool) -> None:
        async def work(cur: AsyncCursor[Any]) -> None:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._q(PAUSE), (self._application, schedule, now, paused)
            )

        await self._run(work)

    async def suspend(self, schedule: str, reason: str | None) -> None:
        async def work(cur: AsyncCursor[Any]) -> None:
            now = await database_now(cur, self._clock)
            await cur.execute(
                self._q(SUSPEND), (self._application, schedule, now, reason)
            )

        await self._run(work)
