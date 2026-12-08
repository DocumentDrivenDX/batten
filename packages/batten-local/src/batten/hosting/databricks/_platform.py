"""Platform assets on the Databricks host: the application inspects, the operator applies.

The host builds the deployment service over the stores schema's ledger and a read-only view
of the workspace, then takes the newest receipt for the declared manifest from the ledger.
Nothing is deployed here: `batten-databricks platform apply` runs on the operator's
workstation under a deployer identity of its own (`_platform_cli.py`). The receipt MAC key is
shared by both sides; an application that holds it could sign a receipt, which the operator
accepts by binding it (the ledger row, not the MAC alone, is what the host reads)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from batten.capabilities import PlatformBindingConfig
from batten.platform import (
    AssetError,
    Audit,
    DeploymentService,
    Release,
    parse_manifest,
)
from batten.platform.databricks import Binding, BundleApi, BundleProvider, ReadOnly
from batten.postgres import StoreFamily
from batten.postgres.platform import PostgresLedger

MIN_KEY_BYTES = 32


@dataclass(frozen=True)
class PlatformOperator:
    """What the operator supplies for `platform_assets`: the workspace reads, the typed
    binding (no credentials), the receipt key, the digest-covered inventory of the declared
    sources, the trusted external release records and the securables they resolve to."""

    api: BundleApi
    binding: Binding
    key: bytes = field(repr=False)
    inventory: Mapping[str, str]
    releases: Mapping[str, Release] = field(default_factory=dict)
    externals: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if len(self.key) < MIN_KEY_BYTES:
            raise ValueError("platform receipt key shorter than 32 bytes")


def service_for(
    operator: PlatformOperator,
    family: StoreFamily,
    *,
    read_only: bool = True,
    audit: Audit | None = None,
) -> DeploymentService:
    """The service over the family's ledger; `read_only` wraps the workspace for the app."""
    api = ReadOnly(operator.api) if read_only else operator.api
    return DeploymentService(
        BundleProvider(api, operator.binding),
        PostgresLedger(family.source, family.scope),
        operator.key,
        operator.binding.environment,
        operator.externals,
        audit,
    )


async def platform_binding(
    declared: object, operator: PlatformOperator, family: StoreFamily
) -> PlatformBindingConfig:
    """The binding for the declared manifest, or `ValueError` while nothing is deployed."""
    manifest = parse_manifest(declared)
    service = service_for(operator, family)
    try:
        receipt = await service.current(manifest)
    except AssetError:
        raise ValueError("the platform ledger is unavailable") from None
    if receipt is None:
        raise ValueError("no platform deployment receipt: run the operator apply first")
    return PlatformBindingConfig(
        service, receipt, operator.inventory, operator.releases
    )
