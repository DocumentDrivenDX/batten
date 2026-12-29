from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from batten.jobs import JobSpec, ScheduleSpec
from batten.postgres import StoreFamily
from batten.postgres.jobs import PostgresJobs

from ._documents import SERVICE, object_fields

JOBS_PROVIDER = "batten.jobs.databricks"
SCHEDULER_PROVIDER = "batten.postgres.jobs"
MAX_ALERTS = 16
HOST_TIMEOUT_SECONDS = 30.0
NOTICE_TEMPLATE = "job-failed"


@dataclass(frozen=True)
class JobsPlan:
    jobs: tuple[JobSpec, ...]
    schedules: tuple[ScheduleSpec, ...]
    prefix: str | None
    run_as: str
    resource: str
    max_seconds: int | None = None
    concurrency: int = 1
    alert_to: tuple[str, ...] = ()

    @property
    def scheduled(self) -> bool:
        return self.prefix is None

    @property
    def functions(self) -> frozenset[str]:
        return frozenset(
            [job.function for job in self.jobs]
            + [schedule.function for schedule in self.schedules]
        )


def jobs_binding(
    consumer: dict[str, str],
    requirement: str,
    resource: str,
    settings: object,
    scheduled: bool = False,
) -> dict[str, Any]:
    return {
        "consumer": consumer,
        "requirement": requirement,
        "provider": SCHEDULER_PROVIDER if scheduled else JOBS_PROVIDER,
        "placement": "remote-worker",
        "ownership": "borrowed",
        "resource": resource,
        "settings": settings,
    }


def jobs_plan(
    bindings: list[Any],
    parsed: tuple[tuple[JobSpec, ...], tuple[ScheduleSpec, ...]],
    extras: dict[str, dict[str, Any]],
    consumer: dict[str, str],
    people: dict[str, dict[str, Any]],
) -> JobsPlan | None:
    services = [name for name in people if SERVICE.fullmatch(name)]
    if not extras:
        if services:
            raise ValueError("service principal without a jobs requirement")
        return None
    jobs, schedules = parsed
    first = object_fields(
        bindings[0],
        "consumer requirement provider placement ownership resource settings",
        "binding",
    )
    scheduled = first["provider"] == SCHEDULER_PROVIDER
    given = first["settings"] if isinstance(first["settings"], dict) else {}
    optional = ["maxSeconds"] if "maxSeconds" in given else []
    if scheduled:
        optional += [n for n in ("concurrency", "alertTo") if n in given]
        names = "runAs"
    else:
        names = "prefix runAs"
    settings = object_fields(
        first["settings"], " ".join([names, *optional]), "jobs settings"
    )
    ceiling = settings.get("maxSeconds")
    prefix, run_as, resource = (
        settings.get("prefix"),
        settings["runAs"],
        first["resource"],
    )
    concurrency = settings.get("concurrency", 1)
    alert_to = settings.get("alertTo", [])
    if (
        (not scheduled and not isinstance(prefix, str))
        or (
            isinstance(prefix, str)
            and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", prefix)
        )
        or run_as not in services
        or services != [run_as]
        or (
            "maxSeconds" in settings
            and (type(ceiling) is not int or ceiling < HOST_TIMEOUT_SECONDS)
        )
        or type(concurrency) is not int
        or concurrency < 1
        or not _recipients(alert_to, people)
        or not isinstance(resource, str)
        or not re.fullmatch(r"jobs:[\w./-]+", resource)
        or bindings
        != [jobs_binding(consumer, n, resource, settings, scheduled) for n in extras]
    ):
        raise ValueError("unsupported jobs binding")
    return JobsPlan(
        jobs,
        schedules,
        prefix,
        run_as,
        resource,
        ceiling,
        concurrency,
        tuple(alert_to),
    )


def _recipients(value: object, people: dict[str, dict[str, Any]]) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= MAX_ALERTS
        and len(set(value)) == len(value)
        and all(isinstance(r, str) and r in people for r in value)
    )


def run_store(family: StoreFamily) -> PostgresJobs:
    return PostgresJobs(family.source, family.scope)
