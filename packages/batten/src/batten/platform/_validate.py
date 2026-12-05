"""Pure validation of a manifest against its inventory and release records."""

from __future__ import annotations

from collections.abc import Mapping

from ._values import AssetError, Manifest, Output, Release, Requirement


def _unique(manifest: Manifest) -> None:
    packages = [p.id for p in manifest.packages]
    needs = [r.id for r in manifest.requirements]
    outputs = [o.id for p in manifest.packages for o in p.outputs]
    for found in (packages, needs):
        if len(set(found)) != len(found):
            raise AssetError("asset_invalid", "duplicate id")
    if len(set(outputs)) != len(outputs):
        raise AssetError("ownership_conflict", "output has two owners")


def _inventory(manifest: Manifest, inventory: Mapping[str, str]) -> None:
    for package in manifest.packages:
        for ref in package.sources:
            if inventory.get(ref.id) != ref.sha256:
                raise AssetError("asset_invalid", f"source {ref.id}")


def _matches(output: Output | None, need: Requirement) -> bool:
    return (
        output is not None
        and output.interface == need.interface
        and output.contract == need.contract
    )


def _sources(manifest: Manifest, releases: Mapping[str, Release]) -> None:
    packages = {p.id: p for p in manifest.packages}
    for need in manifest.requirements:
        source = need.source
        if source.kind == "managed":
            owner = packages.get(source.package)
            if owner is None:
                raise AssetError("asset_invalid", f"package {source.package}")
            found = {o.id: o for o in owner.outputs}.get(source.output)
        else:
            release = releases.get(source.release.id if source.release else "")
            if release is None or release.ref != source.release:
                raise AssetError("dependency_unavailable", need.id)
            found = {o.id: o for o in release.outputs}.get(source.output)
        if not _matches(found, need):
            raise AssetError("asset_invalid", f"output of {need.id}")


def _edges(manifest: Manifest) -> dict[str, tuple[str, ...]]:
    """Package -> packages it needs, by way of its required requirements."""
    needs = {r.id: r for r in manifest.requirements}
    edges: dict[str, tuple[str, ...]] = {}
    for package in manifest.packages:
        targets: list[str] = []
        for name in package.depends_on:
            need = needs.get(name)
            if need is None:
                raise AssetError("asset_invalid", f"dependency {name}")
            if not need.required:
                raise AssetError("asset_invalid", f"{name} is optional")
            if need.source.kind == "managed":
                targets.append(need.source.package)
        edges[package.id] = tuple(targets)
    return edges


def order(manifest: Manifest) -> tuple[str, ...]:
    """Package IDs, dependencies first. A cycle is an `ownership_conflict`."""
    edges = _edges(manifest)
    done: list[str] = []
    active: set[str] = set()

    def visit(name: str) -> None:
        if name in done:
            return
        if name in active:
            raise AssetError("ownership_conflict", "dependency cycle")
        active.add(name)
        for target in edges[name]:
            visit(target)
        active.discard(name)
        done.append(name)

    for name in edges:
        visit(name)
    return tuple(done)


def validate(
    manifest: Manifest,
    inventory: Mapping[str, str],
    releases: Mapping[str, Release] | None = None,
) -> tuple[str, ...]:
    """Refuse duplicates, dangling references, mismatched outputs, unlisted sources and cycles
    before any effect. Returns the package order, dependencies first."""
    _unique(manifest)
    _inventory(manifest, inventory)
    _sources(manifest, releases or {})
    return order(manifest)
