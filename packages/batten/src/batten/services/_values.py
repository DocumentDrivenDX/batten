"""The five service records of CONTRACT-009 and their parsing."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

CODES = frozenset({
    "service_unavailable",
    "service_ambiguous",
    "service_incompatible",
    "artifact_invalid",
    "declaration_invalid",
    "semantics_unchecked",
    "denied",
    "binding_stale",
    "component_cycle",
    "limit_exceeded",
    "store_unavailable",
})
TRANSPORTS = frozenset({"graph", "table", "api", "messaging"})
HEX = frozenset("0123456789abcdef")


class ServicesError(Exception):
    """A refusal with a stable code from CONTRACT-009's error table. It never names a hidden
    target: an absent and a hidden one give the same `service_unavailable`."""

    def __init__(self, code: str, detail: str = "") -> None:
        code = code if code in CODES else "denied"  # e.g. permission_denied
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Application:
    id: str
    application_id: str
    artifact_id: str
    artifact_sha256: str


@dataclass(frozen=True)
class ServiceInterface:
    id: str
    interface_id: str
    version: str
    contract_artifact_id: str
    contract_sha256: str
    module: str
    element: str


@dataclass(frozen=True)
class ServiceExport:
    id: str
    export_id: str
    application_revision: str
    interface_revision: str
    transport: str
    profile_id: str
    profile_version: str
    descriptor_artifact_id: str
    descriptor_sha256: str


@dataclass(frozen=True)
class ServiceRequirement:
    id: str
    requirement_id: str
    application_revision: str
    interface_revision: str
    required: bool
    selected_export: str | None = None


@dataclass(frozen=True)
class ServiceBinding:
    id: str
    binding_id: str
    requirement_revision: str
    export_revision: str
    deployment_revision: str
    resource_binding: str
    evidence_artifact_id: str
    evidence_sha256: str


@dataclass(frozen=True)
class Limits:
    """At most `records` records in one catalog snapshot."""

    records: int = 10_000


@dataclass(frozen=True)
class Catalog:
    applications: tuple[Application, ...] = ()
    interfaces: tuple[ServiceInterface, ...] = ()
    exports: tuple[ServiceExport, ...] = ()
    requirements: tuple[ServiceRequirement, ...] = ()
    digest: str = field(default="")


def digest_of(value: object) -> str:
    """SHA-256 of the canonical JSON encoding (sorted keys, no spaces)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _text(item: Mapping[str, object], key: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value:
        raise ServicesError("declaration_invalid", key)
    return value


def _sha(item: Mapping[str, object], key: str) -> str:
    value = _text(item, key)
    if len(value) != 64 or set(value) - HEX:
        raise ServicesError("artifact_invalid", key)
    return value


def _application(i: Mapping[str, object]) -> Application:
    return Application(
        _text(i, "id"),
        _text(i, "applicationId"),
        _text(i, "artifactId"),
        _sha(i, "artifactSha256"),
    )


def _interface(i: Mapping[str, object]) -> ServiceInterface:
    return ServiceInterface(
        _text(i, "id"),
        _text(i, "interfaceId"),
        _text(i, "version"),
        _text(i, "contractArtifactId"),
        _sha(i, "contractSha256"),
        _text(i, "module"),
        _text(i, "element"),
    )


def _export(i: Mapping[str, object]) -> ServiceExport:
    transport = _text(i, "transport")
    if transport not in TRANSPORTS:
        raise ServicesError("semantics_unchecked", "transport")
    return ServiceExport(
        _text(i, "id"),
        _text(i, "exportId"),
        _text(i, "applicationRevision"),
        _text(i, "interfaceRevision"),
        transport,
        _text(i, "profileId"),
        _text(i, "profileVersion"),
        _text(i, "descriptorArtifactId"),
        _sha(i, "descriptorSha256"),
    )


def _requirement(i: Mapping[str, object]) -> ServiceRequirement:
    required, chosen = i.get("required"), i.get("selectedExport")
    if not isinstance(required, bool) or not (
        chosen is None or isinstance(chosen, str)
    ):
        raise ServicesError("declaration_invalid", "requirement")
    return ServiceRequirement(
        _text(i, "id"),
        _text(i, "requirementId"),
        _text(i, "applicationRevision"),
        _text(i, "interfaceRevision"),
        required,
        chosen or None,
    )


MAX_FIELD = 512


def check_binding(binding: ServiceBinding) -> None:
    """What every store accepts: non-empty fields without NUL or control characters, at most
    512 characters each, and a lowercase hex SHA-256. One rule, so SQLite and PostgreSQL
    agree about what they can hold."""
    for name, value in binding.__dict__.items():
        if not isinstance(value, str) or not value:
            raise ServicesError("declaration_invalid", name)
        if len(value) > MAX_FIELD:
            raise ServicesError("limit_exceeded", name)
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ServicesError("declaration_invalid", name)
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ServicesError("declaration_invalid", name) from None
    digest = binding.evidence_sha256
    if len(digest) != 64 or set(digest) - HEX:
        raise ServicesError("artifact_invalid", "evidence_sha256")


def parse_binding(i: Mapping[str, object]) -> ServiceBinding:
    """A `ServiceBinding` record as stored or exchanged."""
    return ServiceBinding(
        _text(i, "id"),
        _text(i, "bindingId"),
        _text(i, "requirementRevision"),
        _text(i, "exportRevision"),
        _text(i, "deploymentRevision"),
        _text(i, "resourceBinding"),
        _text(i, "evidenceArtifactId"),
        _sha(i, "evidenceSha256"),
    )


class _Identified(Protocol):
    @property
    def id(self) -> str: ...


R = TypeVar("R", bound=_Identified)


def _records(
    raw: object, key: str, build: Callable[[Mapping[str, object]], R]
) -> tuple[R, ...]:
    if not isinstance(raw, Mapping):
        raise ServicesError("declaration_invalid", "catalog")
    items = raw.get(key, ())
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise ServicesError("declaration_invalid", key)
    found: dict[str, tuple[R, Mapping[str, object]]] = {}
    for item in items:
        if not isinstance(item, Mapping):
            raise ServicesError("declaration_invalid", key)
        record = build(item)
        if record.id in found and found[record.id][1] != item:
            raise ServicesError("artifact_invalid", "conflicting revision")
        found[record.id] = (record, item)
    return tuple(record for record, _ in found.values())


def parse_catalog(raw: object, limits: Limits = Limits()) -> Catalog:
    """Parse the five record lists of a catalog snapshot (camelCase, as in
    `services.umf.json`). Same ID with different content is `artifact_invalid`."""
    apps = _records(raw, "applications", _application)
    interfaces = _records(raw, "interfaces", _interface)
    exports = _records(raw, "exports", _export)
    needs = _records(raw, "requirements", _requirement)
    if len(apps) + len(interfaces) + len(exports) + len(needs) > limits.records:
        raise ServicesError("limit_exceeded", "records")
    return Catalog(
        apps,
        interfaces,
        exports,
        needs,
        digest_of(raw),
    )
