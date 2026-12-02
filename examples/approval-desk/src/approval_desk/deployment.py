"""Effect-free admission for the Approval Desk local deployment example."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import TypedDict, cast

from batten.hosting.local import LocalSettings

Document = dict[str, object]
MODULE = "novirhyza-batten-local"
RESOURCE = "local:approval-desk"
INTERFACE = {"id": "batten.data.relational", "version": "1"}
LIMITS = {"bytes": 1_048_576, "items": 1000, "depth": 32}
SETTINGS = {
    "port",
    "max_concurrency",
    "timeout_seconds",
    "max_body_bytes",
    "max_sessions",
    "session_ttl_seconds",
}
PEOPLE = {f"user:{name}@example.org": name for name in ("alex", "blake", "casey")}


class _Settings(TypedDict):
    port: int
    max_concurrency: int
    timeout_seconds: float
    max_body_bytes: int
    max_sessions: int
    session_ttl_seconds: float


@dataclass(frozen=True)
class Deployment:
    model: bytes
    settings: LocalSettings
    people: frozenset[str]


def _require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _object(value: object, label: str, required: str, optional: str = "") -> Document:
    needed = set(required.split())
    if not isinstance(value, dict):
        raise ValueError(f"invalid {label}")
    document = cast(Document, value)
    fields = set(document)
    _require(needed <= fields <= needed | set(optional.split()), f"invalid {label}")
    return document


def _array(value: object, label: str) -> list[object]:
    if not isinstance(value, list):
        raise ValueError(f"invalid {label}")
    return cast(list[object], value)


def _unique(pairs: list[tuple[str, object]]) -> Document:
    result: Document = {}
    for name, value in pairs:
        _require(name not in result, f"duplicate JSON member: {name}")
        result[name] = value
    return result


def _read(path: Path) -> tuple[bytes, Document]:
    with path.open("rb") as source:
        raw = source.read(LIMITS["bytes"] + 1)
    _require(len(raw) <= LIMITS["bytes"], "deployment document exceeds byte limit")
    value: object = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("expected UMF document")
    return raw, cast(Document, value)


def _descriptor(root: Path, kind: str) -> tuple[bytes, Document]:
    key = f"batten.{kind}"
    raw, doc = _read(root / f"{kind}.umf.json")
    _object(doc, "deployment envelope", "umf id vocabularies modules extensions")
    _require(
        doc["umf"] == "0.10.0" and doc["modules"] == [], "unsupported UMF envelope"
    )
    _require(
        doc["vocabularies"] == {key: {"version": "0.1.0"}}, "unsupported vocabulary"
    )
    extensions = _object(doc["extensions"], "extension namespace", key)
    payload = extensions[key]
    if not isinstance(payload, dict):
        raise ValueError(f"invalid {kind} payload")
    descriptor = cast(Document, payload)
    revision = descriptor.get("version")
    name = doc["id"]
    _require(
        isinstance(revision, str)
        and revision
        and isinstance(name, str)
        and name
        and descriptor.get("kind") == kind
        and descriptor.get("id") == name,
        f"invalid {kind} identity",
    )
    return raw, descriptor


def _pin(name: object, raw: bytes) -> Document:
    return {"id": name, "sha256": hashlib.sha256(raw).hexdigest()}


def local_module() -> Document:
    return {"id": "batten.local", "version": version(MODULE)}


def local_cohort() -> Document:
    """Pin the installed distribution versions used by this fixture."""
    names = (
        "novirhyza-batten",
        MODULE,
        "novirhyza-batten-approval-desk",
        "umf-core",
        "umf-access",
        "umf-weft",
        "psycopg",
        "pgserver-pg18",
    )
    versions = {name: version(name) for name in names}
    return _pin("approval-desk.local", json.dumps(versions, sort_keys=True).encode())


def _requirement(app: Document, release: Document) -> str:
    _object(
        app, "composition descriptor", "kind id version sdk requires artifacts hooks"
    )
    _require(
        app["sdk"] == "batten/0.1" and app["hooks"] == [], "unsupported composition"
    )
    _require(
        app["artifacts"] == [release],
        "portable release is outside the artifact inventory",
    )
    requires = _array(app["requires"], "requirements")
    if len(requires) != 1:
        raise ValueError("expected one relational requirement")
    requirement = _object(requires[0], "requirement", "id interface required")
    name = requirement["id"]
    if not isinstance(name, str) or not name:
        raise ValueError("invalid requirement ID")
    _require(
        requirement["required"] is True and requirement["interface"] == INTERFACE,
        "unsupported requirement",
    )
    return name


def _binding(value: object, consumer: Document, requirement: str) -> Document | None:
    bindings = _array(value, "bindings")
    if len(bindings) > 1:
        raise ValueError("duplicate or unsupported bindings")
    if not bindings:
        return None
    binding = _object(
        bindings[0],
        "binding",
        "consumer requirement provider placement ownership resource settings",
    )
    _require(binding["consumer"] == consumer, "binding consumer pin differs")
    _require(binding["requirement"] == requirement, "binding requirement is unknown")
    _require(
        (
            binding["provider"],
            binding["placement"],
            binding["ownership"],
            binding["resource"],
        )
        == ("batten.local.postgres", "in-process", "owned", RESOURCE),
        "unsupported local PostgreSQL binding",
    )
    return _object(binding["settings"], "local settings", " ".join(SETTINGS))


def _access(environment: Document) -> frozenset[str]:
    access = _object(environment["access"], "access", "use manage")
    principals = _array(access["use"], "use principals")
    people: set[str] = set()
    for principal in principals:
        if not isinstance(principal, str) or principal not in PEOPLE:
            raise ValueError("unknown local fixture principal")
        people.add(PEOPLE[principal])
    _require(len(people) == len(principals), "duplicate use principal")
    _require(
        access["manage"] == []
        and environment["roles"] == []
        and environment.get("secrets", []) == []
        and environment["publish"]
        == {"publishers": [], "approvers": [], "approval": "none"}
        and environment.get("data") == {"resource": RESOURCE, "migration": "preserve"},
        "unsupported local fixture policy",
    )
    return frozenset(people)


def load_deployment(root: Path, model: Path, data: Path) -> Deployment:
    """Resolve supplied bytes and the local provider before constructing a runtime."""
    _, env = _descriptor(root, "environment")
    app_raw, app = _descriptor(root, "application")
    host_raw, host = _descriptor(root, "host")
    _object(
        env,
        "environment",
        "kind id version application release host access publish roles",
        "title bindings secrets data",
    )
    _object(
        host, "host", "kind id version mode modules bindings identity limits cohort"
    )
    model_raw, source = _read(model)
    _require(
        source.get("umf") == "0.10.0" and source.get("id") == "batten.approval-desk",
        "unexpected portable model",
    )
    release = _pin(source["id"], model_raw)
    consumer = _pin(app["id"], app_raw)
    _require(env["release"] == release, "portable release pin differs")
    _require(
        env["application"] == {**consumer, "version": app["version"]},
        "composition pin differs",
    )
    _require(
        env["host"] == {**_pin(host["id"], host_raw), "version": host["version"]},
        "host pin differs",
    )
    _require(
        host["mode"] == "local"
        and host["identity"] == "approval-desk.stub"
        and host["modules"] == [local_module()]
        and host["limits"] == LIMITS
        and host["cohort"] == local_cohort(),
        "unsupported local host profile or installed cohort",
    )
    requirement = _requirement(app, release)
    base = _binding(host["bindings"], consumer, requirement)
    override = _binding(env.get("bindings", []), consumer, requirement)
    settings = override if override is not None else base
    if settings is None:
        raise ValueError("required relational binding is missing")
    local = LocalSettings(data=data, **cast(_Settings, settings))
    return Deployment(model_raw, local, _access(env))
