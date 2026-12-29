from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ._values import JobSpec, RunRecord

Clock = Callable[[], datetime]


@dataclass(frozen=True)
class Claimed:
    record: RunRecord
    inputs: Mapping[str, object]


@dataclass(frozen=True)
class ScheduleState:
    paused: bool = False
    suspended: str | None = None


class Store(Protocol):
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
    ) -> tuple[RunRecord, bool]: ...

    async def claim(self, limit: int, now: datetime) -> list[Claimed]: ...

    async def finish(
        self, run_id: str, state: str, code: str | None, now: datetime
    ) -> None: ...

    async def get(self, job: str, run_id: str) -> RunRecord | None: ...

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]: ...

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]: ...

    async def cancel(
        self, job: str, run_id: str, now: datetime
    ) -> RunRecord | None: ...

    async def interrupt_running(self, now: datetime) -> list[str]: ...

    async def cancel_requested(self) -> frozenset[str]: ...

    async def arm(self, schedule: str, now: datetime) -> datetime: ...

    async def schedule_state(self, schedule: str) -> ScheduleState: ...

    async def set_paused(self, schedule: str, paused: bool) -> None: ...

    async def suspend(self, schedule: str, reason: str | None) -> None: ...


class Executor(Protocol):
    async def run(
        self, spec: JobSpec, inputs: Mapping[str, object], record: RunRecord
    ) -> str | None: ...


class Backend(Protocol):
    async def start(
        self,
        spec: JobSpec,
        run_key: str,
        inputs: Mapping[str, object],
        started_by: str,
    ) -> RunRecord: ...

    async def get(self, job: str, run_id: str) -> RunRecord | None: ...

    async def cancel(self, job: str, run_id: str) -> RunRecord | None: ...

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]: ...

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]: ...

    async def schedule_state(self, schedule: str) -> ScheduleState: ...

    async def set_paused(self, schedule: str, paused: bool) -> None: ...
