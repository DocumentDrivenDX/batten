"""Ports a host binds: a durable run store, an executor and the client-facing backend."""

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
    """Durable queue and history. `insert_run` is idempotent by `(job, run_key)` and, for
    scheduled runs, by `(schedule, run_key)`."""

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
        """Return the record and whether it was created; raise `backpressure` when full."""
        ...

    async def claim(self, limit: int, now: datetime) -> list[Claimed]:
        """Atomically move up to `limit` queued runs to running; two callers never share one."""
        ...

    async def finish(
        self, run_id: str, state: str, code: str | None, now: datetime
    ) -> None: ...

    async def get(self, job: str, run_id: str) -> RunRecord | None: ...

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]: ...

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]: ...

    async def cancel(self, job: str, run_id: str, now: datetime) -> RunRecord | None:
        """Cancel a queued run; flag a running one for its supervisor."""
        ...

    async def interrupt_running(self, now: datetime) -> int:
        """Fail runs left `running` by a process that died; call only from the owner at startup.

        Runs are at-most-once: an interrupted run is failed with code `interrupted`, never
        silently re-executed, because the function may not be idempotent.
        """
        ...

    async def cancel_requested(self) -> frozenset[str]:
        """Ids of running runs someone asked to cancel."""
        ...

    async def arm(self, schedule: str, now: datetime) -> datetime:
        """Record the first time a schedule was seen and return it; later calls return the same."""
        ...

    async def schedule_state(self, schedule: str) -> ScheduleState: ...

    async def set_paused(self, schedule: str, paused: bool) -> None: ...

    async def suspend(self, schedule: str, reason: str | None) -> None: ...


class Executor(Protocol):
    """Carries out one run. Return None on success or a failure code; raising fails the run."""

    async def run(
        self, spec: JobSpec, inputs: Mapping[str, object], record: RunRecord
    ) -> str | None: ...


class Backend(Protocol):
    """What the client needs, whether a store and supervisor or a platform scheduler is behind it."""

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
