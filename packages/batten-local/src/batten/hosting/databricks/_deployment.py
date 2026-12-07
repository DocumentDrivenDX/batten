"""Admit an immutable app release and separately approved standalone bindings."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

from batten.contracts import ArtifactRef
from batten.hosting.local.artifacts import parse_json, prepare_release
from batten.jobs import JobsError, JobSpec, ScheduleSpec, parse_jobs, parse_schedules
from batten.umf_postgres.local.prepared import PreparedCommand

from ._stores_binding import StoresPlan, stores_plan

PROFILE = "umf.app.hosted-postgres/1"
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
# Declared settings a deployed host can admit: the capabilities with a Databricks
# provider (object storage also needs the operator to bind one) plus the
# host-independent ones, and realtime on a single instance (its broker is in memory; see
# `DatabricksBindings.realtime`). Everything else HostCapabilities knows (notify, graph,
# messaging, platform assets, browser) needs a durable store or a provider this host does not
# build, so a release that declares one is refused here rather than failing later. Vector
# search and service binding are admitted: the stores binding must list `vector` or
# `services`, and service binding also needs the operator's pinned catalog.
CAPABILITY_REQUIREMENTS = {
    "secrets": "batten.secrets",
    "connections": "batten.network.egress",
    "ontology": "batten.ontology",
    "governed_data": "batten.data.catalog",
    "model": "batten.model",
    "storage": "batten.storage.objects",
    "realtime": "batten.realtime.channels",
    "vector_search": "batten.search.vector",
    "service_binding": "batten.services.binding",
}
REQUIREMENTS = {**JOBS_REQUIREMENTS, **CAPABILITY_REQUIREMENTS}
SERVICE = re.compile(r"service-principal:([A-Za-z0-9-]{8,64})")
MAX_ARCHIVE = 4 * 1024 * 1024


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def bounded(path: Path, limit: int = 1_048_576) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"artifact exceeds byte limit: {path.name}")
    return raw


def object_fields(value: object, fields: str, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise ValueError(f"unsupported {label}")
    return cast(dict[str, Any], value)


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


def pin(identifier: str, raw: bytes) -> dict[str, str]:
    return {"id": identifier, "sha256": digest(raw)}


def installed_cohort() -> dict[str, str]:
    packages = (
        "novirhyza-batten",
        "novirhyza-batten-local",
        "novirhyza-batten-storage",
        "umf-core",
        "umf-access",
        "umf-codegen",
        "umf-weft",
        "psycopg",
        "psycopg-pool",
        "pgserver-pg18",
        "starlette",
        "uvicorn",
        "opentelemetry-sdk",
    )
    installed = {name: version(name) for name in packages}
    return pin(
        "batten.databricks.apps/0.1.0", json.dumps(installed, sort_keys=True).encode()
    )


def principals(env: dict[str, Any], app: dict[str, Any]) -> dict[str, dict[str, Any]]:
    access = object_fields(env["access"], "use manage", "access policy")
    entries = access["use"]
    if (
        access["manage"] != []
        or not isinstance(entries, list)
        or not entries
        or any(not isinstance(entry, str) for entry in entries)
    ):
        raise ValueError("expected explicit application users")
    keys = env["identityBindings"]
    if not isinstance(keys, list) or not isinstance(env["roles"], list):
        raise ValueError("invalid identity bindings or roles")
    people: dict[str, dict[str, Any]] = {}
    seen_subjects: set[str] = set()
    roles = {role["id"] for role in app["roles"]}
    for item in keys:
        binding = object_fields(item, "principal subject key", "identity binding")
        principal, subject, key = (binding[k] for k in ("principal", "subject", "key"))
        if (
            not isinstance(principal, str)
            or not isinstance(subject, str)
            or not _identity_form(principal, subject)
            or not isinstance(key, str)
            or not key
            or len(key) > 256
            or principal in people
            or subject in seen_subjects
        ):
            raise ValueError("invalid or duplicate user identity binding")
        seen_subjects.add(subject)
        email = "" if SERVICE.fullmatch(principal) else principal.removeprefix("user:")
        people[principal] = {
            "id": subject,
            "key": key,
            "email": email,
            "name": email or principal,
            "roles": [],
        }
    if sorted(p for p in people if p.startswith("user:")) != sorted(entries):
        raise ValueError("identity bindings must match allowed users")
    assign_roles(people, roles, env["roles"])
    if any(not p["roles"] for p in people.values()):
        raise ValueError("allowed user has no declared role")
    return people


def _identity_form(principal: str, subject: str) -> bool:
    """A forwarded Databricks user, or a service principal whose subject is its own id."""
    if re.fullmatch(r"user:[^\s@,:]+@[^\s@,:]+", principal):
        return re.fullmatch(r"[0-9]+@[0-9]+", subject) is not None
    service = SERVICE.fullmatch(principal)
    return service is not None and service[1] == subject


def assign_roles(
    people: dict[str, dict[str, Any]], declared: set[str], assignments: list[Any]
) -> None:
    assigned: set[str] = set()
    for item in assignments:
        assignment = object_fields(item, "role principals", "role assignment")
        role, members = assignment["role"], assignment["principals"]
        if (
            not isinstance(role, str)
            or role not in declared
            or role in assigned
            or not isinstance(members, list)
        ):
            raise ValueError("unknown or duplicate role assignment")
        assigned.add(role)
        for member in members:
            if (
                not isinstance(member, str)
                or member not in people
                or role in people[member]["roles"]
            ):
                raise ValueError("invalid or duplicate role member")
            people[member]["roles"].append(role)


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
    jobs: JobsPlan | None = None
    settings: Mapping[str, object] = field(default_factory=dict)
    hooks: tuple[str, ...] = ()
    grants: Mapping[str, frozenset[str] | None] = field(default_factory=dict)
    stores: StoresPlan | None = None

    @property
    def composed(self) -> bool:
        """Whether the host must build capabilities: hooks or declared capability settings."""
        return bool(self.hooks or set(self.settings) - set(JOBS_REQUIREMENTS))


@dataclass(frozen=True)
class JobsPlan:
    """Declared jobs and schedules, the Databricks binding that carries them, and who runs them."""

    jobs: tuple[JobSpec, ...]
    schedules: tuple[ScheduleSpec, ...]
    prefix: str
    run_as: str
    resource: str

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
        "kind id version application release host access publish roles data identityBindings",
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
        host["mode"] != "standalone"
        or host["modules"]
        != [
            MODULE,
            *([JOBS_MODULE] if jobs_extras else []),
            *([CAPABILITIES_MODULE] if composed else []),
        ]
        or host["identity"] != IDENTITY
        or host["limits"] != {"bytes": 1_048_576, "items": 1000, "depth": 32}
        or host["cohort"] != installed_cohort()
    ):
        raise ValueError("unsupported standalone host profile")
    count = 1 + len(jobs_extras)
    _declared_bindings(host["bindings"], count, composed)
    binding = object_fields(
        host["bindings"][0],
        "consumer requirement provider placement ownership resource settings",
        "binding",
    )
    resource = binding["resource"]
    if (
        not isinstance(resource, str)
        or not re.fullmatch(r"postgres:[\w./-]+", resource)
        or binding
        != {
            "consumer": consumer,
            "requirement": "app-data",
            "provider": "batten.postgres.prepared-worker",
            "placement": "child-process",
            "ownership": "borrowed",
            "resource": resource,
            "settings": {},
        }
        or env["data"] != {"resource": resource, "migration": "preserve"}
        or env["publish"] != {"publishers": [], "approvers": [], "approval": "none"}
    ):
        raise ValueError("unsupported PostgreSQL binding or environment policy")
    # Verify and parse the same bytes. Never extract or execute local archive members.
    archived = bounded(archive, MAX_ARCHIVE)
    artifact, command, title, source = prepare_release(archived)
    release = pin(artifact.id, source)
    worker = bounded(directory / "worker.mjs", MAX_ARCHIVE)
    renderer = {
        name: bounded(directory / name, MAX_ARCHIVE) for name in ("app.js", "app.css")
    }
    pins = [release, pin("bundle", archived), pin(PROFILE, worker)]
    pins += [pin(name, raw) for name, raw in renderer.items()]
    if env["release"] != release or app["artifacts"] != pins:
        raise ValueError("release or hosted artifact pins differ")
    doc = cast(dict[str, Any], parse_json(source.decode()))
    people = principals(env, doc["extensions"]["umf.app"])
    operations = tuple(command.value["operations"])
    hooks = declared_hooks(app["hooks"], operations)
    plan = _jobs_plan(
        host["bindings"][1:count], jobs_extras, consumer, operations, people
    )
    stores = stores_plan(host["bindings"][count:], consumer, resource)
    settings = {name: _setting(name, entry) for name, entry in extras.items()}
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
        plan,
        settings,
        hooks,
        action_grants(doc),
        stores,
    )


def action_grants(doc: Mapping[str, Any]) -> dict[str, frozenset[str] | None]:
    """The roles the application declares for each action, by operation id.

    An action whose authorization is `roles` maps to that set. Any other authorization (a
    `policy`, which the host cannot evaluate without the worker's data) maps to None: the host
    does not narrow it, and the hosted worker's own check stays the authority."""
    grants: dict[str, frozenset[str] | None] = {}
    for module in doc.get("modules", []):
        actions = module.get("extensions", {}).get("umf.actions", {}).get("actions", [])
        for action in actions:
            authorization = action.get("authorization")
            roles = (
                authorization.get("roles")
                if isinstance(authorization, dict)
                and authorization.get("kind") == "roles"
                else None
            )
            if roles is not None and not (
                isinstance(roles, list) and all(isinstance(r, str) for r in roles)
            ):
                raise ValueError("invalid action authorization roles")
            grants[action["id"]] = None if roles is None else frozenset(roles)
    return grants


def _setting(name: str, entry: dict[str, Any]) -> object:
    """The declared value as `HostCapabilities` takes it: a jobs entry carries its list in
    `settings[name]` as well."""
    return entry["settings"][name]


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
    settings = object_fields(first["settings"], "prefix runAs", "jobs settings")
    prefix, run_as, resource = settings["prefix"], settings["runAs"], first["resource"]
    if (
        not isinstance(prefix, str)
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", prefix)
        or run_as not in services
        or services != [run_as]
        or not isinstance(resource, str)
        or not re.fullmatch(r"jobs:[\w./-]+", resource)
        or bindings != [jobs_binding(consumer, n, resource, settings) for n in extras]
    ):
        raise ValueError("unsupported jobs binding")
    return JobsPlan(jobs, schedules, prefix, run_as, resource)


def _declared_bindings(bindings: object, count: int, composed: bool) -> None:
    """The app-data binding, one per jobs requirement, and for a composed release one more:
    the stores binding."""
    allowed = {count, *([count + 1] if composed else [])}
    if not isinstance(bindings, list) or len(bindings) not in allowed:
        raise ValueError("exactly the declared bindings required")
