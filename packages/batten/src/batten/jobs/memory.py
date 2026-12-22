"""In-memory `Store`: the reference implementation, for tests and single-process demos.

It loses everything on exit and is not shared between processes; a host that needs
durability binds a database-backed store instead.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime

from batten.jobs import Claimed, JobsError, JobSpec, RunRecord, ScheduleState

FINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "timed_out"})


class MemoryStore:
    def __init__(self) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._inputs: dict[str, Mapping[str, object]] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._schedule_keys: dict[tuple[str, str], str] = {}
        self._flagged: set[str] = set()
        self._armed: dict[str, datetime] = {}
        self._state: dict[str, ScheduleState] = {}

    def _active(self, job: str) -> int:
        return sum(
            1
            for r in self._runs.values()
            if r.job == job and r.state not in FINAL_STATES
        )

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
        existing = self._keys.get((spec.id, run_key))
        if existing is None and schedule is not None:
            existing = self._schedule_keys.get((schedule, run_key))
        if existing is not None:
            return self._runs[existing], False
        if (
            spec.max_concurrency is not None
            and self._active(spec.id) >= spec.max_concurrency
        ):
            raise JobsError("backpressure", spec.id)
        run_id = uuid.uuid4().hex
        record = RunRecord(
            run_id, spec.id, run_key, "queued", now, origin, schedule, started_by
        )
        self._runs[run_id], self._inputs[run_id] = record, dict(inputs)
        self._keys[(spec.id, run_key)] = run_id
        if schedule is not None:
            self._schedule_keys[(schedule, run_key)] = run_id
        return record, True

    async def claim(self, limit: int, now: datetime) -> list[Claimed]:
        queued = sorted(
            (r for r in self._runs.values() if r.state == "queued"),
            key=lambda r: r.created_at,
        )[:limit]
        claimed = []
        for record in queued:
            running = replace(record, state="running", started_at=now)
            self._runs[record.run_id] = running
            claimed.append(Claimed(running, self._inputs[record.run_id]))
        return claimed

    async def finish(
        self, run_id: str, state: str, code: str | None, now: datetime
    ) -> None:
        record = self._runs[run_id]
        if record.state not in FINAL_STATES:
            self._runs[run_id] = replace(
                record, state=state, code=code, finished_at=now
            )
        self._flagged.discard(run_id)

    async def get(self, job: str, run_id: str) -> RunRecord | None:
        record = self._runs.get(run_id)
        return record if record is not None and record.job == job else None

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]:
        found = [r for r in self._runs.values() if r.job == job]
        return sorted(reversed(found), key=lambda r: r.created_at, reverse=True)[:limit]

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]:
        found = [r for r in self._runs.values() if r.schedule == schedule]
        return sorted(reversed(found), key=lambda r: r.created_at, reverse=True)[:limit]

    async def cancel(self, job: str, run_id: str, now: datetime) -> RunRecord | None:
        record = await self.get(job, run_id)
        if record is None or record.final:
            return record
        if record.state == "queued":
            await self.finish(run_id, "cancelled", "cancelled", now)
        else:
            self._flagged.add(run_id)
        return self._runs[run_id]

    async def interrupt_running(self, now: datetime) -> int:
        stuck = [r.run_id for r in self._runs.values() if r.state == "running"]
        for run_id in stuck:
            await self.finish(run_id, "failed", "interrupted", now)
        return len(stuck)

    async def cancel_requested(self) -> frozenset[str]:
        return frozenset(self._flagged)

    async def arm(self, schedule: str, now: datetime) -> datetime:
        return self._armed.setdefault(schedule, now)

    async def schedule_state(self, schedule: str) -> ScheduleState:
        return self._state.get(schedule, ScheduleState())

    async def set_paused(self, schedule: str, paused: bool) -> None:
        current = await self.schedule_state(schedule)
        self._state[schedule] = replace(current, paused=paused, suspended=None)

    async def suspend(self, schedule: str, reason: str | None) -> None:
        current = await self.schedule_state(schedule)
        self._state[schedule] = replace(current, suspended=reason)


__all__ = ["MemoryStore"]
