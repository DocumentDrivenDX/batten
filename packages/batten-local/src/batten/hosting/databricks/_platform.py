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
