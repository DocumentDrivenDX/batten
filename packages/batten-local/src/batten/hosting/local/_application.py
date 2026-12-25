from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from batten.asgi import AppListing, Transfers
from batten.capabilities import (
    BrowserBindingConfig,
    EgressBinding,
    GovernedBindingConfig,
    GraphBindingConfig,
    Hook,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    OntologyBindingConfig,
    PermissionBindingConfig,
    PlatformBindingConfig,
    RealtimeBindingConfig,
    SecretsBinding,
    ServicesBindingConfig,
    StorageBindingConfig,
    VectorBindingConfig,
)
from batten.chromium import ChromiumConfig
from batten.contracts import ArtifactRef, Execution, Operation
from batten.realtime import Audience
from batten.tables import TablePort

from ._bundle import TABLES
from .graphql import GraphqlExposure

if TYPE_CHECKING:
    from tether.client import ClientLimits


@dataclass(frozen=True)
class LocalInvitations:
    allowance: Mapping[str, object]
    grants: Mapping[str, Collection[str]]


@dataclass(frozen=True)
class LocalApplication:
    listing: AppListing
    artifact: ArtifactRef
    model: Path
    assets: Path
    operations: tuple[Operation, ...]
    people: Mapping[str, Mapping[str, object]]
    native_people: dict[str, str]
    memberships: dict[str, list[str]]
    database: dict[str, object]
    execution: Callable[[TablePort, Mapping[str, str]], Execution]
    capability_settings: Mapping[str, object] = field(default_factory=dict)
    secrets: SecretsBinding | None = None
    egress: EgressBinding | None = None
    ontology: OntologyBindingConfig | None = None
    notify: NotifyBindingConfig | None = None
    graph: GraphBindingConfig | None = None
    realtime: RealtimeBindingConfig | None = None
    realtime_audiences: Mapping[str, Audience] | None = None
    realtime_keepalive: float = 15.0
    governed: GovernedBindingConfig | None = None
    models: ModelBindingConfig | None = None
    vectors: VectorBindingConfig | None = None
    messaging: MessagingBindingConfig | None = None
    platform: PlatformBindingConfig | None = None
    services: ServicesBindingConfig | None = None
    permissions: PermissionBindingConfig | None = None
    browser: BrowserBindingConfig | ChromiumConfig | None = None
    storage: StorageBindingConfig | None = None
    hooks: Mapping[str, Hook] = field(default_factory=dict)
    job_subject: str | None = None
    job_interval_seconds: float = 15.0
    graphql: GraphqlExposure | None = None
    transfers: Transfers | None = None
    entitlements: Mapping[str, object] | None = None
    agent_schema: str | None = None
    agent_client_limits: ClientLimits | None = None
    roles: frozenset[str] = frozenset()
    invitations: LocalInvitations | None = None

    def __post_init__(self) -> None:
        for operation in self.operations:
            if operation.id.startswith(TABLES):
                raise ValueError(
                    f"operation {operation.id} has a name of the table port"
                )
