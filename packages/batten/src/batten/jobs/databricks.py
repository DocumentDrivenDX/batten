"""Databricks Jobs as the backend for runs and schedules.

Each declared job and schedule becomes one Databricks job, named `<prefix>.job.<id>` or
`<prefix>.schedule.<id>`. Databricks fires schedules, queues and runs the work, and keeps
the history; this module reconciles definitions, starts runs idempotently, and maps run
state back. It imports no SDK: `api` is a `WorkspaceClient().jobs` (or anything shaped
like it), and `Factories` builds the SDK's request objects.

What the job's task executes is the host's decision (`Factories.task`); the Databricks host
profile supplies `batten-databricks job` for it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from itertools import islice
from typing import Any, Protocol, cast

from batten.jobs import (
    JobsError,
    JobSpec,
    RunRecord,
    ScheduleSpec,
    ScheduleState,
    to_quartz,
)

# Set by the backend per job; a caller's value would change when or how a job starts.
RESERVED = frozenset({
    "name",
    "tasks",
    "parameters",
    "schedule",
    "trigger",
    "continuous",
    "timeout_seconds",
    "max_concurrent_runs",
})
PARAMETERS = ("function", "inputs", "run_key", "started_by")
START_SECONDS = 600  # how long a run may take to get its compute and start the function
_QUEUED = {"PENDING", "QUEUED", "BLOCKED", "WAITING_FOR_RETRY"}
_RUNNING = {"RUNNING", "TERMINATING"}
_RESULTS = {
    "SUCCESS": ("succeeded", None),
    "SUCCESS_WITH_FAILURES": ("failed", "success_with_failures"),
    "CANCELED": ("cancelled", "cancelled"),
    "TIMEDOUT": ("timed_out", "run_timeout"),
    "MAXIMUM_CONCURRENT_RUNS_REACHED": ("failed", "backpressure"),
    "UPSTREAM_CANCELED": ("cancelled", "cancelled"),
}


class Factories(Protocol):
    """Builds Databricks request objects so this module needs no SDK import."""

    def task(self, name: str, function: str) -> object:
        """The task that runs `function`; its compute and code are host choices."""
        ...

    def cron(self, quartz: str, timezone: str, paused: bool) -> object: ...

    def parameters(self, defaults: Mapping[str, str]) -> object: ...

    def settings(self, **fields: object) -> object: ...


class SdkFactories:
    """`Factories` over `databricks-sdk`.

    The host imports the SDK and passes `databricks.sdk.service.jobs` as `sdk`, so this
    package never imports it: `SdkFactories(jobs, task_for)`.
    """

    def __init__(self, sdk: Any, task_for: Callable[[str, str], object]) -> None:
        self._sdk, self._task_for = sdk, task_for

    def task(self, name: str, function: str) -> object:
        return self._task_for(name, function)

    def cron(self, quartz: str, timezone: str, paused: bool) -> object:
        jobs = self._sdk
        return jobs.CronSchedule(
            quartz_cron_expression=quartz,
            timezone_id=timezone,
            pause_status=jobs.PauseStatus.PAUSED
            if paused
            else jobs.PauseStatus.UNPAUSED,
        )

    def parameters(self, defaults: Mapping[str, str]) -> object:
        definition = self._sdk.JobParameterDefinition
        return [definition(name=n, default=v) for n, v in defaults.items()]

    def settings(self, **fields: object) -> object:
        return self._sdk.JobSettings(**fields)


class JsonFactories:
    """`Factories` that produce the Jobs API's plain JSON objects.

    With `DatabricksJobs.definitions()` this renders job definitions for
    `databricks jobs create --json` without importing the SDK.
    """

    def __init__(self, task_for: Callable[[str, str], object]) -> None:
        self._task_for = task_for

    def task(self, name: str, function: str) -> object:
        return self._task_for(name, function)

    def cron(self, quartz: str, timezone: str, paused: bool) -> object:
        return {
            "quartz_cron_expression": quartz,
            "timezone_id": timezone,
            "pause_status": "PAUSED" if paused else "UNPAUSED",
        }

    def parameters(self, defaults: Mapping[str, str]) -> object:
        return [{"name": n, "default": v} for n, v in defaults.items()]

    def settings(self, **fields: object) -> object:
        return dict(fields)


def _items(value: object) -> list[object]:
    return list(cast(Iterable[object], value))


def _text(value: object) -> str:
    return str(getattr(value, "value", value) or "")


def _millis(value: object) -> datetime | None:
    return datetime.fromtimestamp(value / 1000, UTC) if isinstance(value, int) else None


def _gone(error: Exception) -> bool:
    """The platform's answer for an id it does not hold (`NotFound`, `ResourceDoesNotExist`),
    recognised by class name so this module imports no SDK."""
    return any(
        c.__name__ in {"NotFound", "ResourceDoesNotExist"} for c in type(error).__mro__
    )


def _parameter(run: object, name: str) -> str:
    """What a run was started with: the platform keeps it as `job_parameters`."""
    for item in _items(getattr(run, "job_parameters", None) or []):
        if getattr(item, "name", None) == name:
            return str(getattr(item, "value", "") or "")
    return ""


def run_state(life_cycle: str, result: str) -> tuple[str, str | None]:
    """Map Databricks lifecycle and result states to a run state and failure code."""
    if life_cycle in _QUEUED:
        return "queued", None
    if life_cycle in _RUNNING:
        return "running", None
    if life_cycle == "SKIPPED":
        return "cancelled", "skipped"
    if life_cycle == "TERMINATED":
        return _RESULTS.get(result, ("failed", "run_failed"))
    return "failed", "platform_error"


class DatabricksJobs:
    def __init__(
        self,
        api: object,
        factories: Factories,
        prefix: str,
        jobs: Sequence[JobSpec],
        schedules: Sequence[ScheduleSpec] = (),
        *,
        max_input_bytes: int = 8192,
        job_settings: Mapping[str, object] | None = None,
    ) -> None:
        self._api, self._factories, self._prefix = api, factories, prefix
        self._jobs = {job.id: job for job in jobs}
        self._schedules = {schedule.id: schedule for schedule in schedules}
        self._ids: dict[str, int] = {}
        self._max_input_bytes = max_input_bytes
        # Job-level fields a task cannot carry, such as `environments` for serverless
        # compute, `run_as` or `tags`. Fields the backend owns are refused (RESERVED).
        self._extra = dict(job_settings or {})
        if RESERVED & self._extra.keys():
            raise ValueError("job_settings names a field the backend owns")

    def _call(self, method: str, *args: object, **kwargs: object) -> object:
        return getattr(self._api, method)(*args, **kwargs)

    async def _remote(self, method: str, *args: object, **kwargs: object) -> object:
        return await asyncio.to_thread(self._call, method, *args, **kwargs)

    def _name(self, kind: str, ident: str) -> str:
        return f"{self._prefix}.{kind}.{ident}"

    async def _job_id(self, name: str) -> int:
        if name not in self._ids:
            found = _items(await self._remote("list", name=name))
            for job in found:
                if getattr(getattr(job, "settings", None), "name", None) == name:
                    self._ids[name] = int(getattr(job, "job_id"))
        if name not in self._ids:
            raise JobsError("unknown_job", name)
        return self._ids[name]

    def _definition(
        self, name: str, function: str, *, schedule: object | None, spec: JobSpec | None
    ) -> Mapping[str, object]:
        defaults = dict.fromkeys(PARAMETERS, "")
        defaults.update(function=function, inputs="{}")
        defaults["started_by"] = "" if spec else "schedule"
        fields: dict[str, object] = {
            **self._extra,
            "name": name,
            "tasks": [self._factories.task(name, function)],
            "parameters": self._factories.parameters(defaults),
            "max_concurrent_runs": (spec.max_concurrency if spec else None) or 1,
        }
        if schedule is not None:
            fields["schedule"] = schedule
        if spec is not None and spec.timeout_ms is not None:
            # The platform counts from the trigger, so its limit also covers the start-up.
            fields["timeout_seconds"] = START_SECONDS - (-spec.timeout_ms // 1000)
        return fields

    def definitions(self) -> dict[str, Mapping[str, object]]:
        """The Databricks job definition for every declared job and schedule, by name."""
        wanted: list[tuple[str, Mapping[str, object]]] = []
        for spec in self._jobs.values():
            name = self._name("job", spec.id)
            wanted.append((
                name,
                self._definition(name, spec.function, schedule=None, spec=spec),
            ))
        for item in self._schedules.values():
            name = self._name("schedule", item.id)
            quartz, zone = to_quartz(item.when, item.timezone)
            cron = self._factories.cron(quartz, zone, paused=False)
            wanted.append((
                name,
                self._definition(name, item.function, schedule=cron, spec=None),
            ))
        return dict(wanted)

    async def declare(self) -> dict[str, int]:
        """Create or reset the Databricks job for every declared job and schedule."""
        wanted = self.definitions()
        for name, fields in wanted.items():
            await self._upsert(name, fields)
        return {name: self._ids[name] for name in wanted}

    async def _upsert(self, name: str, fields: Mapping[str, object]) -> None:
        try:
            job_id = await self._job_id(name)
        except JobsError:
            created = await self._remote("create", **fields)
            self._ids[name] = int(getattr(created, "job_id"))
            return
        await self._remote(
            "reset", job_id, new_settings=self._factories.settings(**fields)
        )

    async def start(
        self,
        spec: JobSpec,
        run_key: str,
        inputs: Mapping[str, object],
        started_by: str,
    ) -> RunRecord:
        payload = json.dumps(dict(inputs), separators=(",", ":"))
        if len(payload.encode()) > self._max_input_bytes:
            raise JobsError("invalid_request", "inputs")
        name = self._name("job", spec.id)
        job_id = await self._job_id(name)
        token = hashlib.sha256(f"{name}:{run_key}".encode()).hexdigest()
        parameters = {
            "function": spec.function,
            "inputs": payload,
            "run_key": run_key,
            "started_by": started_by,
        }
        started = await self._remote(
            "run_now", job_id, idempotency_token=token, job_parameters=parameters
        )
        run = await self._remote("get_run", getattr(started, "run_id"))
        return self._record(run, spec.id, run_key=run_key, by=started_by)

    def _record(
        self,
        run: object,
        job: str,
        *,
        run_key: str = "",
        by: str | None = None,
        schedule: str | None = None,
    ) -> RunRecord:
        if schedule is None and not run_key:
            run_key = _parameter(run, "run_key")
            by = by or _parameter(run, "started_by") or None
        status = getattr(run, "state", None)
        state, code = run_state(
            _text(getattr(status, "life_cycle_state", "")),
            _text(getattr(status, "result_state", "")),
        )
        started = _millis(getattr(run, "start_time", None))
        ended = _millis(getattr(run, "end_time", None))
        return RunRecord(
            str(getattr(run, "run_id")),
            job,
            run_key,
            state,
            started or datetime.now(UTC),
            "schedule" if schedule else "api",
            schedule,
            by,
            started,
            ended if ended else None,
            code,
        )

    async def get(self, job: str, run_id: str) -> RunRecord | None:
        spec = self._jobs.get(job)
        if spec is None or not run_id.isdecimal():
            return None
        job_id = await self._job_id(self._name("job", spec.id))
        try:
            run = await self._remote("get_run", int(run_id))
        except Exception as error:
            if _gone(error):
                return None
            raise
        if getattr(run, "job_id", None) != job_id:
            return None
        return self._record(run, job)

    async def cancel(self, job: str, run_id: str) -> RunRecord | None:
        if await self.get(job, run_id) is None:
            return None
        await self._remote("cancel_run", int(run_id))
        return await self.get(job, run_id)

    async def _history(
        self, name: str, job: str, limit: int, schedule: str | None
    ) -> list[RunRecord]:
        job_id = await self._job_id(name)
        runs = await self._remote("list_runs", job_id=job_id, limit=limit)
        newest = islice(cast(Iterable[object], runs), limit)
        return [self._record(run, job, schedule=schedule) for run in newest]

    async def runs(self, job: str, limit: int) -> Sequence[RunRecord]:
        if job not in self._jobs:
            return []
        return await self._history(self._name("job", job), job, limit, None)

    async def schedule_runs(self, schedule: str, limit: int) -> Sequence[RunRecord]:
        spec = self._schedules.get(schedule)
        if spec is None:
            return []
        name = self._name("schedule", schedule)
        return await self._history(name, spec.function, limit, schedule)

    async def schedule_state(self, schedule: str) -> ScheduleState:
        job_id = await self._job_id(self._name("schedule", schedule))
        job = await self._remote("get", job_id)
        cron = getattr(getattr(job, "settings", None), "schedule", None)
        return ScheduleState(
            paused=_text(getattr(cron, "pause_status", "")) == "PAUSED"
        )

    async def set_paused(self, schedule: str, paused: bool) -> None:
        spec = self._schedules.get(schedule)
        if spec is None:
            raise JobsError("unknown_schedule", schedule)
        job_id = await self._job_id(self._name("schedule", schedule))
        quartz, zone = to_quartz(spec.when, spec.timezone)
        cron = self._factories.cron(quartz, zone, paused)
        await self._remote(
            "update", job_id, new_settings=self._factories.settings(schedule=cron)
        )


__all__ = [
    "DatabricksJobs",
    "Factories",
    "JsonFactories",
    "SdkFactories",
    "run_state",
]
