"""The client-facing backend over a `Store`: what a host with its own supervisor binds."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from ._store import Clock, ScheduleState, Store
from ._values import JobSpec, RunRecord


class StoreBackend:
    """Starts, reads and cancels runs in a `Store`; a `Supervisor` executes them."""

    def __init__(self, store: Store, clock: Clock = lambda: datetime.now(UTC)) -> None:
        self._store, self._clock = store, clock

    async def start(
        self,
        spec: JobSpec,
        run_key: str,
        inputs: Mapping[str, object],
        started_by: str,
    ) -> RunRecord:
        record, _created = await self._store.insert_run(
            spec,
            run_key,
            inputs,
            origin="api",
            schedule=None,
            started_by=started_by,
            now=self._clock(),
        )
        return record

    async def get(self, job: str, run_id: str) -> RunRecord | None:
        return await self._store.get(job, run_id)

    async def cancel(self, job: str, run_id: str) -> RunRecord | None:
        return await self._store.cancel(job, run_id, self._clock())

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]:
        return await self._store.runs(job, limit)

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]:
        return await self._store.schedule_runs(schedule, limit)

    async def schedule_state(self, schedule: str) -> ScheduleState:
        return await self._store.schedule_state(schedule)

    async def set_paused(self, schedule: str, paused: bool) -> None:
        await self._store.set_paused(schedule, paused)
