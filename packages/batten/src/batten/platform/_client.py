"""What an application sees at runtime: resolved outputs, never the deployment authority."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ._service import Assessment, DeploymentService, Receipt
from ._values import AssetError, Manifest, Pin


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


@dataclass(frozen=True)
class AssetRef:
    """An opaque native reference and the access the declaration requested; use it with
    the owning capability. It grants nothing by itself."""

    requirement: str
    interface: Pin
    ref: str
    access: tuple[str, ...]


class Inspector(Protocol):
    async def inspect(self) -> Assessment: ...


@dataclass(frozen=True)
class Deployment:
    """The operator's service and the receipt of what it deployed for this manifest."""

    service: DeploymentService
    receipt: Receipt
    manifest: Manifest

    async def inspect(self) -> Assessment:
        return await self.service.inspect(self.receipt, self.manifest)


_FAILURES = {"not_ready": "asset_not_ready", "denied": "asset_denied"}


class Assets:
    def __init__(
        self, manifest: Manifest, inspector: Inspector, authority: Authority | None
    ) -> None:
        self._manifest, self._inspector, self._authority = (
            manifest,
            inspector,
            authority,
        )

    def requirements(self) -> tuple[str, ...]:
        """The declared requirement IDs."""
        return tuple(r.id for r in self._manifest.requirements)

    async def resolve(self, requirement: str) -> AssetRef | None:
        """Inspect now and return the native reference. `None` for an inactive optional
        requirement; a required one that is not ready raises `asset_not_ready`."""
        name = f"platform:resolve:{requirement}"
        outcome = "ok"
        try:
            if self._authority is not None:
                await self._authority.check(name)
            return await self._resolve(requirement)
        except AssetError as error:
            outcome = error.code
            raise
        finally:
            if self._authority is not None:
                await self._authority.observe(name, outcome, False)

    async def _resolve(self, requirement: str) -> AssetRef | None:
        need = {r.id: r for r in self._manifest.requirements}.get(requirement)
        if need is None:
            raise AssetError("asset_invalid", "requirement")
        found = {o.requirement: o for o in (await self._inspector.inspect()).outputs}
        state = found[need.id]
        if state.state == "ready":
            return AssetRef(need.id, need.interface, state.ref, need.access)
        if state.state == "inactive":
            return None
        raise AssetError(_FAILURES.get(state.state, "asset_not_ready"), need.id)


def create_assets(
    manifest: Manifest, inspector: Inspector, authority: Authority | None = None
) -> Assets:
    return Assets(manifest, inspector, authority)


class AssetsContext(Protocol):
    def assets(self) -> Assets: ...


def assets(context: AssetsContext) -> Assets:
    """The invocation's asset client; `batten.capabilities` supplies the context."""
    return context.assets()
