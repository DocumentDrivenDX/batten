"""Pure resolution: validate joins and artifacts, choose one export or refuse, emit evidence."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from ._values import (
    Catalog,
    ServiceExport,
    ServiceRequirement,
    ServicesError,
    digest_of,
)

Qualified = Mapping[str, frozenset[tuple[str, str]]]


@dataclass(frozen=True)
class Resolution:
    """The inert evidence for one requirement. `export` is `None` when an optional
    requirement has no candidate: it stays inactive and cannot be called."""

    requirement: ServiceRequirement
    export: ServiceExport | None
    evidence: Mapping[str, object]
    evidence_sha256: str


def validate_catalog(catalog: Catalog) -> None:
    """Every child agrees with exactly one parent and target; no dangling reference."""
    apps = {a.id for a in catalog.applications}
    interfaces = {i.id for i in catalog.interfaces}
    exports = {e.id for e in catalog.exports}
    for export in catalog.exports:
        if (
            export.application_revision not in apps
            or export.interface_revision not in interfaces
        ):
            raise ServicesError("declaration_invalid", export.id)
    for need in catalog.requirements:
        known = (
            need.application_revision in apps and need.interface_revision in interfaces
        )
        if not known or (need.selected_export and need.selected_export not in exports):
            raise ServicesError("declaration_invalid", need.id)


def verify_artifacts(catalog: Catalog, artifacts: Mapping[str, bytes]) -> None:
    """Every original artifact is present and matches its SHA-256; one ID, one digest."""
    wanted: list[tuple[str, str]] = [
        *((a.artifact_id, a.artifact_sha256) for a in catalog.applications),
        *((i.contract_artifact_id, i.contract_sha256) for i in catalog.interfaces),
        *((e.descriptor_artifact_id, e.descriptor_sha256) for e in catalog.exports),
    ]
    seen: dict[str, str] = {}
    for name, digest in wanted:
        body = artifacts.get(name)
        if seen.setdefault(name, digest) != digest or body is None:
            raise ServicesError("artifact_invalid", name)
        if hashlib.sha256(body).hexdigest() != digest:
            raise ServicesError("artifact_invalid", name)


def evidence_for(
    catalog: Catalog,
    need: ServiceRequirement,
    export: ServiceExport,
    deployment: str,
) -> tuple[Mapping[str, object], str]:
    """The resolution evidence: snapshot, consumer, provider, revisions, descriptor,
    profile, deployment and the dependency edge used by lifecycle checks."""
    apps = {a.id: a for a in catalog.applications}
    face = {i.id: i for i in catalog.interfaces}[export.interface_revision]
    consumer, provider = (
        apps[need.application_revision],
        apps[export.application_revision],
    )
    evidence: dict[str, object] = {
        "catalog": catalog.digest,
        "consumer": [consumer.id, consumer.artifact_id, consumer.artifact_sha256],
        "provider": [provider.id, provider.artifact_id, provider.artifact_sha256],
        "requirement": need.id,
        "export": export.id,
        "interface": [face.id, face.contract_artifact_id, face.contract_sha256],
        "descriptor": [export.descriptor_artifact_id, export.descriptor_sha256],
        "transport": [export.transport, export.profile_id, export.profile_version],
        "deployment": deployment,
        "edge": [consumer.id, provider.id, need.required],
    }
    return evidence, digest_of(evidence)


def _candidates(
    catalog: Catalog, need: ServiceRequirement, visible: Callable[[str], bool]
) -> list[ServiceExport]:
    found = [e for e in catalog.exports if visible(e.id)]
    if need.selected_export is not None:
        chosen = [e for e in found if e.id == need.selected_export]
        if chosen and chosen[0].interface_revision != need.interface_revision:
            raise ServicesError("service_incompatible", need.id)
        return chosen
    return [e for e in found if e.interface_revision == need.interface_revision]


def resolve(
    catalog: Catalog,
    requirement: str,
    qualified: Qualified,
    deployment: str,
    visible: Callable[[str], bool] = lambda export: True,
) -> Resolution:
    """Choose the one visible export that implements the exact interface revision.

    No candidate: `service_unavailable` (required) or an inactive resolution (optional).
    Several without an explicit selection: `service_ambiguous`. A profile the host has not
    qualified: `service_incompatible`. Nothing picks the first or newest."""
    validate_catalog(catalog)
    need = {r.id: r for r in catalog.requirements}.get(requirement)
    if need is None:
        raise ServicesError("service_unavailable")
    found = _candidates(catalog, need, visible)
    if not found:
        if need.required:
            raise ServicesError("service_unavailable")
        return Resolution(need, None, {}, "")
    if len(found) > 1:
        raise ServicesError("service_ambiguous")
    export = found[0]
    if (export.profile_id, export.profile_version) not in qualified.get(
        export.transport, frozenset()
    ):
        raise ServicesError("service_incompatible", export.transport)
    evidence, digest = evidence_for(catalog, need, export, deployment)
    return Resolution(need, export, evidence, digest)


def startup_order(
    catalog: Catalog,
    qualified: Qualified,
    deployment: str,
    visible: Callable[[str], bool] = lambda export: True,
) -> tuple[str, ...]:
    """Application revisions, providers first, over every resolvable required requirement.
    A required cycle is `component_cycle`; no order is guessed."""
    edges: dict[str, set[str]] = {a.id: set() for a in catalog.applications}
    for need in catalog.requirements:
        if not need.required:
            continue
        found = resolve(catalog, need.id, qualified, deployment, visible).export
        if found is not None:
            edges[need.application_revision].add(found.application_revision)
    done: list[str] = []
    active: set[str] = set()

    def visit(name: str) -> None:
        if name in done:
            return
        if name in active:
            raise ServicesError("component_cycle")
        active.add(name)
        for target in sorted(edges[name]):
            visit(target)
        active.discard(name)
        done.append(name)

    for name in edges:
        visit(name)
    return tuple(done)
