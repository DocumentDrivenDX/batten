"""Platform assets: admit the declared manifest against a deployment, then serve clients."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from batten.contracts import ExecutionScope
from batten.platform import (
    AssetError,
    Assets,
    Deployment,
    DeploymentService,
    Manifest,
    Receipt,
    Release,
    create_assets,
    parse_manifest,
    validate,
)

from ._authority import Capture, ScopeAuthority, ScopeGate


@dataclass(frozen=True)
class PlatformBindingConfig:
    """Operator configuration: the deployment service, the receipt of what it deployed for
    this application, the digest-covered inventory and trusted external release records."""

    service: DeploymentService
    receipt: Receipt
    inventory: Mapping[str, str]
    releases: Mapping[str, Release] = field(default_factory=dict)


class PlatformAssets:
    """The declared manifest and, once admitted, the deployment it runs against."""

    def __init__(
        self,
        declared: object | None,
        binding: PlatformBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self.binding, self._gate, self._capture = binding, gate, capture
        self.manifest: Manifest | None = (
            parse_manifest(declared) if declared is not None else None
        )

    def admit(self) -> None:
        manifest, binding = self.manifest, self.binding
        if manifest is None:
            return
        if binding is None:
            raise AssetError("asset_unsupported", "no deployment bound")
        validate(manifest, binding.inventory, binding.releases)
        service = binding.service
        if not service.supports({p.format for p in manifest.packages}):
            raise AssetError("asset_unsupported", "format")
        receipt = binding.receipt
        if not service.verify(receipt) or receipt.manifest != manifest.digest:
            raise AssetError("asset_invalid", "receipt")

    def build(self, scope: ExecutionScope) -> Assets:
        manifest, binding = self.manifest, self.binding
        if manifest is None or binding is None:
            raise AssetError("capability_unavailable")
        authority = ScopeAuthority(self._gate, scope, self._capture, AssetError)
        deployment = Deployment(binding.service, binding.receipt, manifest)
        return create_assets(manifest, deployment, authority)
