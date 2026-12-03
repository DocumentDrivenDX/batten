"""Admit an immutable app release and separately approved standalone bindings."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

from batten.contracts import ArtifactRef
from batten.hosting.local.artifacts import parse_json, prepare_release
from batten.umf_postgres.local.prepared import PreparedCommand

PROFILE = "umf.app.hosted-postgres/1"
MODULE = {"id": "batten.databricks.apps", "version": "0.1.0"}
IDENTITY = "databricks.apps.forwarded-user"
REQUIREMENT = {
    "id": "app-data",
    "interface": {"id": "batten.data.relational", "version": "1"},
    "required": True,
}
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
        "umf-core",
        "umf-access",
        "umf-codegen",
        "umf-weft",
        "psycopg",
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
            or not re.fullmatch(r"user:[^\s@,:]+@[^\s@,:]+", principal)
            or not isinstance(subject, str)
            or not re.fullmatch(r"[0-9]+@[0-9]+", subject)
            or not isinstance(key, str)
            or not key
            or len(key) > 256
            or principal in people
            or subject in seen_subjects
        ):
            raise ValueError("invalid or duplicate user identity binding")
        seen_subjects.add(subject)
        email = principal.removeprefix("user:")
        people[principal] = {
            "id": subject,
            "key": key,
            "email": email,
            "name": email,
            "roles": [],
        }
    if sorted(people) != sorted(entries):
        raise ValueError("identity bindings must match allowed users")
    assign_roles(people, roles, env["roles"])
    if any(not p["roles"] for p in people.values()):
        raise ValueError("allowed user has no declared role")
    return people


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
    if (
        app["sdk"] != "batten/0.1"
        or app["requires"] != [REQUIREMENT]
        or app["hooks"] != []
    ):
        raise ValueError("unsupported application composition")
    if (
        host["mode"] != "standalone"
        or host["modules"] != [MODULE]
        or host["identity"] != IDENTITY
        or host["limits"] != {"bytes": 1_048_576, "items": 1000, "depth": 32}
        or host["cohort"] != installed_cohort()
    ):
        raise ValueError("unsupported standalone host profile")
    if not isinstance(host["bindings"], list) or len(host["bindings"]) != 1:
        raise ValueError("exactly one PostgreSQL binding required")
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
    return Deployment(
        artifact,
        command,
        tuple(command.value["operations"]),
        principals(env, doc["extensions"]["umf.app"]),
        source,
        worker,
        renderer,
        title,
        resource,
    )
