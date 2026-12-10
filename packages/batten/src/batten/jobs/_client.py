"""Client for `batten.jobs.runs/1` and `batten.jobs.schedules/1` (CONTRACT-020/021)."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Protocol, TypeVar

from batten.contracts import Actor

from ._cron import next_firings, recurrence
from ._store import Backend, Clock
from ._values import JobsError, JobSpec, RunRecord, ScheduleSpec

RUN_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
MAX_INPUT_BYTES = 65536
MAX_LIST = 200
T = TypeVar("T")


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


class Run:
    """A handle on one run. Reading it asks the backend each time."""

    def __init__(self, owner: Jobs, spec: JobSpec, record: RunRecord) -> None:
        self._owner, self._spec, self.run_id = owner, spec, record.run_id

    async def record(self) -> RunRecord:
        return await self._owner.read(self._spec, self.run_id)

    async def status(self) -> str:
        return (await self.record()).state

    async def cancel(self) -> RunRecord:
        return await self._owner.cancel(self._spec, self.run_id)


class Job:
    def __init__(self, owner: Jobs, spec: JobSpec) -> None:
        self._owner, self._spec = owner, spec

    async def start(self, inputs: Mapping[str, object], *, run_key: str) -> Run:
        """Start a run, or return the existing one for `run_key`."""
        record = await self._owner.start(self._spec, inputs, run_key)
        return Run(self._owner, self._spec, record)

    async def runs(self, limit: int = 20) -> Sequence[RunRecord]:
        return await self._owner.history(self._spec, limit)


class Schedule:
    def __init__(self, owner: Jobs, spec: ScheduleSpec) -> None:
        self._owner, self.spec = owner, spec

    async def pause(self) -> None:
        await self._owner.pause(self.spec, True)

    async def resume(self) -> None:
        await self._owner.pause(self.spec, False)

    async def next_firings(self, count: int = 5) -> list[datetime]:
        if type(count) is not int or not 1 <= count <= MAX_LIST:
            raise JobsError("invalid_request", self.spec.id)
        rule = recurrence(self.spec.when, self.spec.timezone)
        return next_firings(rule, self._owner.now(), count)

    async def history(self, limit: int = 20) -> Sequence[RunRecord]:
        return await self._owner.schedule_history(self.spec, limit)


class Jobs:
    def __init__(
        self,
        jobs: Sequence[JobSpec],
        schedules: Sequence[ScheduleSpec],
        backend: Backend,
        actor: Actor,
        authority: Authority | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._jobs = {job.id: job for job in jobs}
        self._schedules = {schedule.id: schedule for schedule in schedules}
        self._backend, self._actor = backend, actor
        self._authority, self._clock = authority, clock

    def now(self) -> datetime:
        return self._clock()

    def job(self, id: str) -> Job:
        spec = self._jobs.get(id)
        if spec is None:
            raise JobsError("unknown_job", id)
        return Job(self, spec)

    def schedule(self, id: str) -> Schedule:
        spec = self._schedules.get(id)
        if spec is None:
            raise JobsError("unknown_schedule", id)
        return Schedule(self, spec)

    async def start(
        self, spec: JobSpec, inputs: Mapping[str, object], run_key: str
    ) -> RunRecord:
        if not isinstance(run_key, str) or not RUN_KEY.fullmatch(run_key):
            raise JobsError("invalid_request", "run_key")
        _bounded(inputs)
        return await self._run(
            f"jobs:start:{spec.id}",
            True,
            lambda: self._backend.start(spec, run_key, inputs, self._actor.subject),
        )

    async def read(self, spec: JobSpec, run_id: str) -> RunRecord:
        async def call() -> RunRecord:
            record = await self._backend.get(spec.id, run_id)
            if record is None:
                raise JobsError("unknown_run", run_id)
            return record

        return await self._run(f"jobs:read:{spec.id}", False, call)

    async def cancel(self, spec: JobSpec, run_id: str) -> RunRecord:
        async def call() -> RunRecord:
            record = await self._backend.cancel(spec.id, run_id)
            if record is None:
                raise JobsError("unknown_run", run_id)
            return record

        return await self._run(f"jobs:cancel:{spec.id}", True, call)

    async def history(self, spec: JobSpec, limit: int) -> Sequence[RunRecord]:
        _limit(limit)
        return await self._run(
            f"jobs:read:{spec.id}", False, lambda: self._backend.runs(spec.id, limit)
        )

    async def schedule_history(
        self, spec: ScheduleSpec, limit: int
    ) -> Sequence[RunRecord]:
        _limit(limit)
        return await self._run(
            f"schedules:read:{spec.id}",
            False,
            lambda: self._backend.schedule_runs(spec.id, limit),
        )

    async def pause(self, spec: ScheduleSpec, paused: bool) -> None:
        verb = "pause" if paused else "resume"
        await self._run(
            f"schedules:{verb}:{spec.id}",
            True,
            lambda: self._backend.set_paused(spec.id, paused),
        )

    async def _run(
        self, name: str, mutation: bool, call: Callable[[], Awaitable[T]]
    ) -> T:
        outcome = "ok"
        try:
            if self._authority is not None:
                await self._authority.check(name)
            return await call()
        except JobsError as error:
            outcome = error.code
            raise
        finally:
            if self._authority is not None:
                await self._authority.observe(name, outcome, mutation)


def _limit(limit: object) -> None:
    if type(limit) is not int or not 1 <= limit <= MAX_LIST:
        raise JobsError("invalid_request", "limit")


def _bounded(inputs: Mapping[str, object]) -> None:
    try:
        size = len(json.dumps(inputs, allow_nan=False).encode())
    except (TypeError, ValueError):
        raise JobsError("invalid_request", "inputs") from None
    if size > MAX_INPUT_BYTES:
        raise JobsError("invalid_request", "inputs")


class JobsContext(Protocol):
    def jobs(self) -> Jobs: ...


def job(context: JobsContext, id: str) -> Job:
    return context.jobs().job(id)


def schedule(context: JobsContext, id: str) -> Schedule:
    return context.jobs().schedule(id)


def create_jobs(
    jobs: Sequence[JobSpec],
    schedules: Sequence[ScheduleSpec],
    backend: Backend,
    actor: Actor,
    authority: Authority | None = None,
    clock: Clock = lambda: datetime.now(UTC),
) -> Jobs:
    return Jobs(jobs, schedules, backend, actor, authority, clock)
