from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from ._cron import Recurrence, recurrence
from ._store import Clock, Executor, ScheduleState, Store
from ._values import JobsError, JobSpec, RunRecord, ScheduleSpec

GRACE = timedelta(seconds=60)
MAX_STEPS = 100_000
Access = Callable[[ScheduleSpec], Awaitable[bool]]
Ended = Callable[[RunRecord, str, str | None], Awaitable[None]]


def firing_key(schedule: str, at: datetime) -> str:
    return f"schedule:{schedule}:{at.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}"


def _latest_firing(
    rule: Recurrence, cursor: datetime, now: datetime
) -> datetime | None:
    first = rule.next_after(cursor)
    if first is None or first > now:
        return None
    lo, hi = cursor, now
    span = hi - lo
    while span > timedelta(seconds=1):
        probe = lo + span / 2
        following = rule.next_after(probe)
        if following is not None and following <= now:
            lo = probe
        else:
            hi = probe
        span = hi - lo
    latest = None
    following = rule.next_after(lo)
    while following is not None and following <= now:
        latest = following
        following = rule.next_after(following)
    return latest


def due_firings(
    rule: Recurrence,
    catch_up: str,
    armed: datetime,
    last: datetime | None,
    now: datetime,
) -> list[datetime]:
    cursor = armed if last is None else max(armed, last)
    if catch_up == "latest":
        latest = _latest_firing(rule, cursor, now)
        return [] if latest is None else [latest]
    cursor = max(cursor, now - GRACE - timedelta(seconds=1))
    due: list[datetime] = []
    for _ in range(MAX_STEPS):
        following = rule.next_after(cursor)
        if following is None or following > now:
            break
        due.append(following)
        cursor = following
    return [at for at in due if now - at <= GRACE]


class Supervisor:
    def __init__(
        self,
        store: Store,
        executor: Executor,
        jobs: Sequence[JobSpec],
        schedules: Sequence[ScheduleSpec] = (),
        *,
        clock: Clock = lambda: datetime.now(UTC),
        access: Access | None = None,
        capacity: int = 4,
        ended: Ended | None = None,
    ) -> None:
        self._specs: dict[str, JobSpec] = {job.id: job for job in jobs}
        self._for_schedule: dict[str, JobSpec] = {}
        for schedule in schedules:
            spec = next((j for j in jobs if j.function == schedule.function), None)
            self._for_schedule[schedule.id] = spec or JobSpec(
                f"schedule:{schedule.id}", schedule.function
            )
        self._store, self._executor, self._clock = store, executor, clock
        self._schedules = tuple(schedules)
        self._rules = {s.id: recurrence(s.when, s.timezone) for s in schedules}
        self._access, self._capacity, self._ended = access, capacity, ended
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._last: dict[str, datetime] = {}
        self._abandoned = False

    async def tick(self) -> None:
        now = self._clock()
        for schedule in self._schedules:
            await self._fire(schedule, now)
        await self._cancel_flagged()
        await self._start_queued(now)

    async def recover(self) -> list[str]:
        return await self._store.interrupt_running(self._clock())

    def job_ids(self) -> frozenset[str]:
        return frozenset(
            spec.id for spec in (*self._specs.values(), *self._for_schedule.values())
        )

    def abandon(self) -> None:
        self._abandoned = True
        for task in self._tasks.values():
            task.cancel()

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.wait(list(self._tasks.values()))

    async def run_forever(self, interval: float = 15.0) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(interval)

    async def _fire(self, schedule: ScheduleSpec, now: datetime) -> None:
        state = await self._store.schedule_state(schedule.id)
        if state.paused or state.suspended is not None:
            return
        if self._access is not None and not await self._access(schedule):
            await self._store.suspend(schedule.id, "access_lost")
            return
        armed = await self._store.arm(schedule.id, now)
        for at in due_firings(
            self._rules[schedule.id],
            schedule.catch_up,
            armed,
            self._last.get(schedule.id),
            now,
        ):
            if not await self._insert(schedule, at, now):
                break
            self._last[schedule.id] = at

    async def _insert(
        self, schedule: ScheduleSpec, at: datetime, now: datetime
    ) -> bool:
        spec = self._for_schedule[schedule.id]
        try:
            await self._store.insert_run(
                spec,
                firing_key(schedule.id, at),
                {},
                origin="schedule",
                schedule=schedule.id,
                started_by=None,
                now=now,
            )
        except JobsError as error:
            if error.code != "backpressure":
                raise
            return False
        return True

    async def _cancel_flagged(self) -> None:
        for run_id in await self._store.cancel_requested():
            task = self._tasks.get(run_id)
            if task is not None:
                task.cancel()

    def _spec_for(self, record: RunRecord) -> JobSpec | None:
        if record.origin == "schedule" or record.schedule is not None:
            return (
                None
                if record.schedule is None
                else self._for_schedule.get(record.schedule)
            )
        return self._specs.get(record.job)

    async def _start_queued(self, now: datetime) -> None:
        room = self._capacity - len(self._tasks)
        if room <= 0:
            return
        for claimed in await self._store.claim(room, now):
            record = claimed.record
            spec = self._spec_for(record)
            if spec is None:
                await self._store.finish(record.run_id, "failed", "unknown_job", now)
                continue
            task = asyncio.create_task(self._execute(spec, claimed.inputs, record))
            self._tasks[record.run_id] = task
            task.add_done_callback(
                lambda _t, rid=record.run_id: self._tasks.pop(rid, None)
            )

    async def _execute(
        self, spec: JobSpec, inputs: Mapping[str, object], record: RunRecord
    ) -> None:
        state, code = "succeeded", None
        try:
            limit = None if spec.timeout_ms is None else spec.timeout_ms / 1000
            async with asyncio.timeout(limit):
                code = await self._executor.run(spec, inputs, record)
            if code is not None:
                state = "failed"
        except TimeoutError:
            state, code = "timed_out", "run_timeout"
        except asyncio.CancelledError:
            if self._abandoned:
                raise
            state, code = "cancelled", "cancelled"
        except Exception:
            state, code = "failed", "execution_error"
        await self._store.finish(record.run_id, state, code, self._clock())
        if self._ended is not None:
            await self._ended(record, state, code)


__all__ = ["ScheduleState", "Supervisor", "due_firings", "firing_key"]
