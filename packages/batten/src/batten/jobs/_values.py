"""Declared jobs and schedules, run records and the error type (CONTRACT-020/021)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
RunState = Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
FINAL_STATES: frozenset[str] = frozenset({
    "succeeded",
    "failed",
    "cancelled",
    "timed_out",
})
CATCH_UP = frozenset({"none", "latest"})


class JobsError(Exception):
    """A refusal with a stable code: `unknown_job`, `unknown_schedule`, `unknown_run`,
    `permission_denied`, `suspended`, `backpressure`, `run_timeout`, `invalid_request`,
    `capability_unavailable` or `unsupported_schedule`."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class JobSpec:
    id: str
    function: str
    timeout_ms: int | None = None
    max_concurrency: int | None = None


@dataclass(frozen=True)
class ScheduleSpec:
    id: str
    function: str
    when: str
    timezone: str
    catch_up: str = "none"


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    job: str
    run_key: str
    state: str
    created_at: datetime
    origin: str = "api"
    schedule: str | None = None
    started_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    code: str | None = None

    @property
    def final(self) -> bool:
        return self.state in FINAL_STATES


def _items(raw: object, key: str) -> Sequence[Mapping[str, object]]:
    if isinstance(raw, Mapping) and set(raw) == {key} and key in raw:
        raw = raw[key]
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise JobsError("invalid_request", key)
    if not all(isinstance(item, Mapping) for item in raw):
        raise JobsError("invalid_request", key)
    return raw


def _name(value: object, what: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise JobsError("invalid_request", what)
    return value


def _limit(item: Mapping[str, object], key: str) -> int | None:
    value = item.get(key)
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise JobsError("invalid_request", key)
    return value


def parse_jobs(raw: object) -> tuple[JobSpec, ...]:
    """Parse `{jobs: [...]}` or the bare list; ids must be unique."""
    specs = []
    for item in _items(raw, "jobs"):
        if not set(item) <= {"id", "function", "timeout_ms", "max_concurrency"}:
            raise JobsError("invalid_request", "jobs")
        specs.append(
            JobSpec(
                _name(item.get("id"), "id"),
                _name(item.get("function"), "function"),
                _limit(item, "timeout_ms"),
                _limit(item, "max_concurrency"),
            )
        )
    if len({spec.id for spec in specs}) != len(specs):
        raise JobsError("invalid_request", "duplicate job")
    return tuple(specs)
