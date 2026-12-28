from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from batten.contracts import ArtifactRef, HostConfig, Operation
from batten.entitlements import EntitlementSettings
from batten.hosting.local.artifacts import parse_json
from batten.jobs import JobsError, JobSpec, ScheduleSpec, parse_jobs, parse_schedules
from batten.runtime import job_limit
from batten.umf_postgres.local.prepared import PreparedCommand

from . import _declared, _lock, _stores_binding
from ._admission import check_admission
from ._authors import check_authors
from ._channels import PROFILE as PROFILE
from ._channels import declared_settings
from ._documents import (
    SERVICE,
    admitting_groups,
    bounded,
    digest,
    group_roles,
    object_fields,
    pin,
    principals,
)
from ._group_names import GroupNames, group_names
from ._invited import InvitationsPlan, invitations_plan
from ._profiles import APPS, LOCK, cohort_profile
from ._profiles import MCP_LOCK as MCP_LOCK
from ._profiles import installed_cohort as installed_cohort
from ._relational import DataBinding, binding_settings, data_binding
from ._release import MAX_ARCHIVE, read_release
from ._stores_binding import StoresPlan, check_declared, stores_plan

MODULE = {"id": "batten.databricks.apps", "version": "0.1.0"}
IDENTITY = "databricks.apps.forwarded-user"
PLATFORM_APPS, PLATFORM_NAMES = "apps", frozenset({"apps"})
REQUIREMENT = {
    "id": "app-data",
    "interface": {"id": "batten.data.relational", "version": "1"},
    "required": True,
}
JOBS_MODULE = {"id": "batten.databricks.jobs", "version": "0.1.0"}
JOBS_PROVIDER = "batten.jobs.databricks"
JOBS_REQUIREMENTS = {
    "jobs": "batten.jobs.runs",
    "schedules": "batten.jobs.schedules",
}
CAPABILITIES_MODULE = {"id": "batten.databricks.capabilities", "version": "0.1.0"}
CAPABILITY_REQUIREMENTS = {
    "secrets": "batten.secrets",
    "connections": "batten.network.egress",
    "ontology": "batten.ontology",
    "governed_data": "batten.data.catalog",
    "model": "batten.model",
    "agents": "batten.agent",
    "storage": "batten.storage.objects",
    "realtime": "batten.realtime.channels",
    "graph_data": "batten.data.graph",
    "channels": "batten.notify",
    "vector_search": "batten.search.vector",
    "service_binding": "batten.services.binding",
    "messaging": "batten.messaging.channels",
    "platform_assets": "batten.platform.assets",
    "browser": "batten.browser",
    "people": "batten.identity",
    "batch_tables": "batten.tables.batch",
    "invitations": "batten.invitations",
}
REQUIREMENTS = {**JOBS_REQUIREMENTS, **CAPABILITY_REQUIREMENTS}
HOST_TIMEOUT_SECONDS = 30.0
STANDALONE, EMBEDDED = "standalone", "embedded"
RENDERER = {STANDALONE: ("app.js", "app.css"), EMBEDDED: ()}


def descriptor(root: Path, kind: str) -> tuple[bytes, dict[str, Any]]:
    raw = bounded(root / f"{kind}.umf.json")
    key = f"batten.{kind}"
    doc = object_fields(
        parse_json(raw.decode()),
        "umf id vocabularies modules extensions",
        "UMF envelope",
    )
    if (
        doc["umf"] != "0.10.0"
        or doc["modules"] != []
        or doc["vocabularies"] != {key: {"version": "0.1.0"}}
    ):
        raise ValueError("unsupported deployment vocabulary")
    ext = object_fields(doc["extensions"], key, "extension namespace")[key]
    if (
        not isinstance(ext, dict)
        or ext.get("kind") != kind
        or ext.get("id") != doc["id"]
        or not isinstance(doc["id"], str)
        or not doc["id"]
        or not isinstance(ext.get("version"), str)
        or not ext["version"]
    ):
        raise ValueError("deployment document identity differs")
    return raw, ext


OPERATOR = "databricks-operator"
installed = _lock.installed


def locked(profile: str = LOCK) -> _lock.Installed:
    return _lock.exact(_lock.load(profile))


def check_cohort(cohort: object) -> None:
    if cohort_profile(cohort) is None:
        raise ValueError("unsupported Databricks host profile")


def check_installed(
    wheels: tuple[_declared.Wheel, ...],
    install: _declared.Install | None = None,
    profile: str = LOCK,
) -> None:
    lock = _lock.load(profile)
    if profile in APPS:
        found = _declared.install_problems(install)
    else:
        found, wheels = [], tuple(w for w in wheels if w.name in lock["own"])
    found += _lock.differences(lock, installed(), wheels)
    if found:
        raise ValueError(
            f"dependency_unapproved: installed distributions differ from the {profile} lock: "
            + ", ".join(found)
        )


def app_data(
    host: dict[str, Any], consumer: dict[str, str], env: dict[str, Any]
) -> tuple[str, DataBinding]:
    if not isinstance(host["bindings"], list) or not host["bindings"]:
        raise ValueError("exactly the declared bindings required")
    binding = object_fields(
        host["bindings"][0],
        "consumer requirement provider placement ownership resource settings",
        "binding",
    )
    resource = binding["resource"]
    data = data_binding(binding["provider"], binding["settings"])
    if (
        not isinstance(resource, str)
        or not re.fullmatch(r"postgres:[\w./-]+", resource)
        or binding
        != {
            "consumer": consumer,
            "requirement": "app-data",
            "provider": data.provider,
            "placement": data.placement,
            "ownership": "borrowed",
            "resource": resource,
            "settings": binding_settings(data),
        }
        or env["data"] != {"resource": resource, "migration": "preserve"}
        or env["publish"] != {"publishers": [], "approvers": [], "approval": "none"}
    ):
        raise ValueError("unsupported PostgreSQL binding or environment policy")
    check_cohort(host["cohort"])
    return resource, data


@dataclass(frozen=True)
class Deployment:
    artifact: ArtifactRef
    command: PreparedCommand | None
    operation_names: tuple[str, ...]
    identities: dict[str, dict[str, Any]]
    source: bytes
    worker: bytes
    renderer: dict[str, bytes]
    title: str
    resource: str
    ddl: tuple[str, ...]
    jobs: JobsPlan | None = None
    settings: Mapping[str, object] = field(default_factory=dict)
    hooks: tuple[str, ...] = ()
    grants: Mapping[str, frozenset[str] | None] = field(default_factory=dict)
    stores: StoresPlan | None = None
    data: DataBinding = field(default_factory=DataBinding)
    group_roles: Mapping[str, frozenset[str]] = field(default_factory=dict)
    admitting: frozenset[str] = frozenset()
    mode: str = STANDALONE
    operations: tuple[Operation, ...] = ()
    own_operations: bool = False
    entitlements: EntitlementSettings | None = None
    group_names: GroupNames = None
    invitations: InvitationsPlan | None = None
    wheels: tuple[_declared.Wheel, ...] = ()
    install: _declared.Install | None = None
    authors: tuple[str, ...] = ()
    profile: str = LOCK
    platform: str = field(kw_only=True)
    environment_sha256: str = ""

    def __post_init__(self) -> None:
        for function in sorted(self.jobs.functions if self.jobs else ()):
            self.job_seconds(function)

    @property
    def composed(self) -> bool:
        return bool(self.hooks or set(self.settings) - set(JOBS_REQUIREMENTS))

    @property
    def job_config(self) -> HostConfig:
        return HostConfig(
            self.artifact,
            self.operations,
            1,
            HOST_TIMEOUT_SECONDS,
            max_job_seconds=None if self.jobs is None else self.jobs.max_seconds,
        )

    def job_seconds(self, function: str) -> float:
        jobs = () if self.jobs is None else self.jobs.jobs
        declared = [j.timeout_ms for j in jobs if j.function == function]
        timeout_ms = min((ms for ms in declared if ms is not None), default=None)
        return job_limit(self.job_config, function, timeout_ms)


@dataclass(frozen=True)
class JobsPlan:
    jobs: tuple[JobSpec, ...]
    schedules: tuple[ScheduleSpec, ...]
    prefix: str
    run_as: str
    resource: str
    max_seconds: int | None = None

    @property
    def functions(self) -> frozenset[str]:
        return frozenset(
            [job.function for job in self.jobs]
            + [schedule.function for schedule in self.schedules]
        )


def job_requirements(requires: object) -> dict[str, dict[str, Any]]:
    if not isinstance(requires, list) or requires[:1] != [REQUIREMENT]:
        raise ValueError("unsupported application composition")
    extras: dict[str, dict[str, Any]] = {}
    for item in requires[1:]:
        entry = object_fields(item, "id interface required settings", "requirement")
        name = entry["id"]
        expected = {"id": REQUIREMENTS.get(name), "version": "1"}
        if (
            name in extras
            or entry["interface"] != expected
            or entry["required"] is not True
            or not isinstance(entry["settings"], dict)
            or (name not in JOBS_REQUIREMENTS and set(entry["settings"]) != {name})
        ):
            raise ValueError(f"unsupported requirement: {name}")
        extras[name] = entry
    return extras


def declared_hooks(value: object, operations: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("unsupported application composition")
    names = [
        object_fields(item, "operation", "hook declaration")["operation"]
        for item in value
    ]
    if any(not isinstance(n, str) for n in names) or len(set(names)) != len(names):
        raise ValueError("unsupported application composition")
    unknown = sorted(set(names) - set(operations))
    if unknown:
        raise ValueError(
            "hook names an operation the application does not declare: "
            + ", ".join(unknown)
        )
    return tuple(names)


def parse_plan(
    extras: dict[str, dict[str, Any]], operations: tuple[str, ...]
) -> tuple[tuple[JobSpec, ...], tuple[ScheduleSpec, ...]]:
    try:
        jobs = parse_jobs(extras["jobs"]["settings"]) if "jobs" in extras else ()
        schedules = (
            parse_schedules(extras["schedules"]["settings"])
            if "schedules" in extras
            else ()
        )
    except JobsError:
        raise ValueError("invalid jobs declaration") from None
    functions = {job.function for job in jobs} | {s.function for s in schedules}
    if not functions <= set(operations):
        unknown = ", ".join(sorted(functions - set(operations)))
        raise ValueError(f"job function is not an application operation: {unknown}")
    return jobs, schedules


def jobs_binding(
    consumer: dict[str, str], requirement: str, resource: str, settings: object
) -> dict[str, Any]:
    return {
        "consumer": consumer,
        "requirement": requirement,
        "provider": JOBS_PROVIDER,
        "placement": "remote-worker",
        "ownership": "borrowed",
        "resource": resource,
        "settings": settings,
    }


def load(directory: Path, archive: Path, approved_environment: str) -> Deployment:
    env_raw, env = descriptor(directory, "environment")
    if digest(env_raw) != approved_environment:
        raise ValueError("environment approval digest differs")
    object_fields(
        env,
        "kind id version application release host access publish roles data identityBindings authors"
        + (" groupRoles" if "groupRoles" in env else "")
        + (" groupNames" if "groupNames" in env else ""),
        "environment",
    )
    app_raw, app = descriptor(directory, "application")
    host_raw, host = descriptor(directory, "host")
    object_fields(
        app,
        "kind id version sdk requires artifacts hooks"
        + (" wheels" if "wheels" in app else "")
        + (" install" if "install" in app else ""),
        "application",
    )
    object_fields(
        host,
        "kind id version mode modules bindings identity limits cohort platform",
        "host",
    )
    consumer = pin(app["id"], app_raw)
    if env["application"] != {**consumer, "version": app["version"]} or env["host"] != {
        **pin(host["id"], host_raw),
        "version": host["version"],
    }:
        raise ValueError("deployment document pins differ")
    if app["sdk"] != "batten/0.1":
        raise ValueError("unsupported application composition")
    extras = job_requirements(app["requires"])
    jobs_extras = {k: v for k, v in extras.items() if k in JOBS_REQUIREMENTS}
    composed = bool(app["hooks"] or set(extras) - set(JOBS_REQUIREMENTS))
    if (
        host["mode"] not in RENDERER
        or host["modules"]
        != [
            MODULE,
            *([JOBS_MODULE] if jobs_extras else []),
            *([CAPABILITIES_MODULE] if composed else []),
        ]
        or host["identity"] != IDENTITY
        or host["platform"] not in PLATFORM_NAMES
        or host["limits"] != {"bytes": 1_048_576, "items": 1000, "depth": 32}
    ):
        raise ValueError("unsupported Databricks host profile")
    count = 1 + len(jobs_extras)
    resource, data = app_data(host, consumer, env)
    _declared_bindings(
        host["bindings"],
        count,
        composed
        or data.shared
        or "groupRoles" in env
        or "groupNames" in env
        or host["mode"] == EMBEDDED,
    )
    if "batch_tables" in extras and not data.tables:
        raise ValueError("batch_tables needs a deployment that serves UMF tables")
    renderer = {
        name: bounded(directory / name, MAX_ARCHIVE) for name in RENDERER[host["mode"]]
    }
    release = read_release(
        bounded(archive, MAX_ARCHIVE),
        directory,
        renderer,
        (env["release"], app["artifacts"]),
        tables=data.tables,
    )
    if data.tables and jobs_extras and not release.own_operations:
        raise ValueError(
            "a deployment that serves UMF tables takes jobs only when the release declares "
            "its own operations"
        )
    groups = group_roles(env, release.roles)
    admitting = admitting_groups(env)
    people = principals(env, release.roles, admitting=bool(admitting))
    operations = release.names
    bindings = host["bindings"]
    plan = _jobs_plan(bindings[1:count], jobs_extras, consumer, operations, people)
    _check_functions(plan, release.jobs)
    stores = check_declared(
        set(extras),
        stores_plan(bindings[count:], consumer, resource),
        embedded=host["mode"] == EMBEDDED,
    )
    settings = declared_settings(extras, release.command, stores)
    if admitting:
        check_admission(stores, release.command is not None or data.tables)
    _stores_binding.check_shared_stores(data.shared, stores)
    invited = invitations_plan(
        settings, env["access"], release, stores, data.per_person, plan is not None
    )
    return Deployment(
        release.artifact,
        release.command,
        operations,
        people,
        release.source,
        release.worker,
        renderer,
        release.title,
        resource,
        release.ddl,
        plan,
        settings,
        declared_hooks(app["hooks"], operations),
        release.grants,
        stores,
        data,
        groups,
        admitting,
        host["mode"],
        release.operations,
        release.own_operations,
        release.entitlements,
        group_names(env),
        invited,
        _declared.declared_wheels(app.get("wheels")),
        _declared.declared_install(app.get("install"), directory),
        check_authors(env["authors"]),
        cohort_profile(host["cohort"]) or LOCK,
        approved_environment,
        platform=host["platform"],
    )


def _jobs_plan(
    bindings: list[Any],
    extras: dict[str, dict[str, Any]],
    consumer: dict[str, str],
    operations: tuple[str, ...],
    people: dict[str, dict[str, Any]],
) -> JobsPlan | None:
    services = [name for name in people if SERVICE.fullmatch(name)]
    if not extras:
        if services:
            raise ValueError("service principal without a jobs requirement")
        return None
    jobs, schedules = parse_plan(extras, operations)
    first = object_fields(
        bindings[0],
        "consumer requirement provider placement ownership resource settings",
        "binding",
    )
    limited = isinstance(first["settings"], dict) and "maxSeconds" in first["settings"]
    settings = object_fields(
        first["settings"],
        "prefix runAs" + (" maxSeconds" if limited else ""),
        "jobs settings",
    )
    ceiling = settings.get("maxSeconds")
    prefix, run_as, resource = settings["prefix"], settings["runAs"], first["resource"]
    if (
        not isinstance(prefix, str)
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", prefix)
        or run_as not in services
        or services != [run_as]
        or (limited and (type(ceiling) is not int or ceiling < HOST_TIMEOUT_SECONDS))
        or not isinstance(resource, str)
        or not re.fullmatch(r"jobs:[\w./-]+", resource)
        or bindings != [jobs_binding(consumer, n, resource, settings) for n in extras]
    ):
        raise ValueError("unsupported jobs binding")
    return JobsPlan(jobs, schedules, prefix, run_as, resource, ceiling)


def _check_functions(plan: JobsPlan | None, allowed: frozenset[str] | None) -> None:
    if plan and allowed is not None and (refused := sorted(plan.functions - allowed)):
        raise ValueError(
            "job function without `job: true` in the release: " + ", ".join(refused)
        )


def _declared_bindings(bindings: object, count: int, stores: bool) -> None:
    allowed = {count, *([count + 1] if stores else [])}
    if not isinstance(bindings, list) or len(bindings) not in allowed:
        raise ValueError("exactly the declared bindings required")
