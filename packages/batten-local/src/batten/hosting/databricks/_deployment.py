"""Admit an immutable app release and separately approved standalone bindings."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

from batten.contracts import ArtifactRef, HostConfig, Operation
from batten.entitlements import EntitlementSettings
from batten.hosting.local.artifacts import (
    parse_json,
    prepare_release,
    release_operations,
)
from batten.jobs import JobsError, JobSpec, ScheduleSpec, parse_jobs, parse_schedules
from batten.runtime import job_limit
from batten.umf_postgres.local.install_plan import INSTALL_PLAN, read_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand

from ._channels import PROFILE as PROFILE
from ._channels import declared_settings, profile_of
from ._documents import (
    SERVICE,
    bounded,
    digest,
    group_roles,
    object_fields,
    pin,
    principals,
)
from ._relational import DataBinding, binding_settings, data_binding
from ._stores_binding import StoresPlan, check_declared, stores_plan

MODULE = {"id": "batten.databricks.apps", "version": "0.1.0"}
IDENTITY = "databricks.apps.forwarded-user"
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
# Declared settings a deployed host can admit: those with a Databricks provider, host-independent
# ones, those backed by the store schema, and those an operator binds (graph data, `_graph.py`).
# Others are refused here.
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
}
REQUIREMENTS = {**JOBS_REQUIREMENTS, **CAPABILITY_REQUIREMENTS}
MAX_ARCHIVE = 4 * 1024 * 1024
HOST_TIMEOUT_SECONDS = 30.0
# Who owns the HTTP app (CONTRACT-004): Batten, or an application that embeds the host.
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


def installed_cohort(lakebase: bool = False) -> dict[str, str]:
    """The pinned set of installed packages; a Lakebase deployment adds the SDK that mints
    its database credential."""
    packages = (
        "novirhyza-batten",
        "novirhyza-batten-local",
        "novirhyza-batten-storage",
        "psycopg",
        "psycopg-pool",
        "pgserver-pg18",
        "starlette",
        "uvicorn",
        "opentelemetry-sdk",
    )
    installed = {
        name: version(name)
        for name in (*packages, *(("databricks-sdk",) if lakebase else ()))
    }
    return pin(
        "batten.databricks.apps/0.1.0", json.dumps(installed, sort_keys=True).encode()
    )


def check_cohort(cohort: object, data: DataBinding) -> None:
    if cohort != installed_cohort(data.pin is not None):
        raise ValueError("unsupported Databricks host profile")


def app_data(
    host: dict[str, Any], consumer: dict[str, str], env: dict[str, Any]
) -> tuple[str, DataBinding]:
    """The `app-data` binding: its resource and provider, which must be exactly what the
    environment and the pinned cohort approve."""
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
            "placement": "child-process",
            "ownership": "borrowed",
            "resource": resource,
            "settings": binding_settings(data),
        }
        or env["data"] != {"resource": resource, "migration": "preserve"}
        or env["publish"] != {"publishers": [], "approvers": [], "approval": "none"}
    ):
        raise ValueError("unsupported PostgreSQL binding or environment policy")
    check_cohort(host["cohort"], data)
    return resource, data


@dataclass(frozen=True)
class Deployment:
    artifact: ArtifactRef
    command: PreparedCommand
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
    mode: str = STANDALONE
    operations: tuple[Operation, ...] = ()
    entitlements: EntitlementSettings | None = None

    def __post_init__(self) -> None:
        for function in sorted(self.jobs.functions if self.jobs else ()):
            self.job_seconds(function)  # refuses more than the operator allows

    @property
    def composed(self) -> bool:
        """Whether the host must build capabilities: hooks or declared capability settings."""
        return bool(self.hooks or set(self.settings) - set(JOBS_REQUIREMENTS))

    @property
    def job_config(self) -> HostConfig:
        """The limits of the one-call host that a job process runs."""
        return HostConfig(
            self.artifact,
            self.operations,
            1,
            HOST_TIMEOUT_SECONDS,
            max_job_seconds=None if self.jobs is None else self.jobs.max_seconds,
        )

    def job_seconds(self, function: str) -> float:
        """How long one run of `function` may take. A run knows its function and not which
        job started it, so the smallest `timeout_ms` among the function's jobs counts."""
        jobs = () if self.jobs is None else self.jobs.jobs
        declared = [j.timeout_ms for j in jobs if j.function == function]
        timeout_ms = min((ms for ms in declared if ms is not None), default=None)
        return job_limit(self.job_config, function, timeout_ms)


@dataclass(frozen=True)
class JobsPlan:
    """Declared jobs and schedules, the Databricks binding that carries them, and who runs them."""

    jobs: tuple[JobSpec, ...]
    schedules: tuple[ScheduleSpec, ...]
    prefix: str
    run_as: str
    resource: str
    max_seconds: int | None = None  # the operator's ceiling for one run

    @property
    def functions(self) -> frozenset[str]:
        return frozenset(
            [job.function for job in self.jobs]
            + [schedule.function for schedule in self.schedules]
        )


def job_requirements(requires: object) -> dict[str, dict[str, Any]]:
    """The requirements after the relational one, by id; each settings object is kept as is.

    Jobs and schedules also take a Databricks binding in the host document; the capability
    requirements take none, because their operator bindings are code the operator runs."""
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
            raise ValueError("unsupported requirement")
        extras[name] = entry
    return extras


def declared_hooks(value: object, operations: tuple[str, ...]) -> tuple[str, ...]:
    """Hooks are named by operation only. The release never supplies code: the operator's
    composition must supply exactly this set, so a hook cannot be added or dropped without a
    new approved descriptor."""
    if not isinstance(value, list):
        raise ValueError("unsupported application composition")
    names = [
        object_fields(item, "operation", "hook declaration")["operation"]
        for item in value
    ]
    if (
        any(not isinstance(n, str) for n in names)
        or len(set(names)) != len(names)
        or not set(names) <= set(operations)
    ):
        raise ValueError("hook names an operation the application does not declare")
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
        raise ValueError("job function is not an application operation")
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
        "kind id version application release host access publish roles data identityBindings"
        + (" groupRoles" if "groupRoles" in env else ""),
        "environment",
    )
    app_raw, app = descriptor(directory, "application")
    host_raw, host = descriptor(directory, "host")
    object_fields(app, "kind id version sdk requires artifacts hooks", "application")
    object_fields(
        host, "kind id version mode modules bindings identity limits cohort", "host"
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
        or host["limits"] != {"bytes": 1_048_576, "items": 1000, "depth": 32}
    ):
        raise ValueError("unsupported Databricks host profile")
    count = 1 + len(jobs_extras)
    _declared_bindings(host["bindings"], count, composed or host["mode"] == EMBEDDED)
    resource, data = app_data(host, consumer, env)
    # Verify and parse the same bytes. Never extract or execute local archive members.
    archived = bounded(archive, MAX_ARCHIVE)
    artifact, command, title, source, grants, slots, entitled = prepare_release(
        archived
    )
    release = pin(artifact.id, source)
    worker = bounded(directory / "worker.mjs", MAX_ARCHIVE)
    renderer = {
        name: bounded(directory / name, MAX_ARCHIVE) for name in RENDERER[host["mode"]]
    }
    installation = bounded(directory / INSTALL_PLAN, MAX_ARCHIVE)
    pins = [release, pin("bundle", archived), pin(profile_of(command), worker)]
    pins += [pin(name, raw) for name, raw in renderer.items()]
    pins.append(pin(INSTALL_PLAN, installation))
    if env["release"] != release or app["artifacts"] != pins:
        raise ValueError("release or hosted artifact pins differ")
    doc = cast(dict[str, Any], parse_json(source.decode()))
    people = principals(env, doc["extensions"]["umf.app"])
    operations = tuple(command.value["operations"])
    bindings = host["bindings"]
    plan = _jobs_plan(bindings[1:count], jobs_extras, consumer, operations, people)
    stores = check_declared(
        set(extras),
        stores_plan(bindings[count:], consumer, resource),
        embedded=host["mode"] == EMBEDDED,
    )
    settings = declared_settings(extras, command, stores)
    return Deployment(
        artifact,
        command,
        operations,
        people,
        source,
        worker,
        renderer,
        title,
        resource,
        read_install_plan(command, installation),
        plan,
        settings,
        declared_hooks(app["hooks"], operations),
        grants,
        stores,
        data,
        group_roles(
            env, {role["id"] for role in doc["extensions"]["umf.app"]["roles"]}
        ),
        host["mode"],
        entitled.apply(release_operations(operations, slots)),
        entitled.settings,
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


def _declared_bindings(bindings: object, count: int, stores: bool) -> None:
    """The app-data binding, one per jobs requirement, and one more where a stores binding
    has a use: in a composed release or an embedded host."""
    allowed = {count, *([count + 1] if stores else [])}
    if not isinstance(bindings, list) or len(bindings) not in allowed:
        raise ValueError("exactly the declared bindings required")
