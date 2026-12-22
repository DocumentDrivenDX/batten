"""Host composition shared by every host: build capabilities, then wrap execution in hooks.

A host supplies operator bindings, its audit capture and the gate it will later point at its
own host. The permission ledger binding is part of the bindings, so a host that wants every
risky request checked passes it here once."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Protocol

from batten.capabilities import (
    BatchTablesBindingConfig,
    BrowserBindingConfig,
    Capture,
    DirectoryBindingConfig,
    EgressBinding,
    ExecutablesBindingConfig,
    GovernedBindingConfig,
    GraphBindingConfig,
    Hook,
    HostCapabilities,
    InvitationsBindingConfig,
    JobsBindingConfig,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    OntologyBindingConfig,
    PeopleBindingConfig,
    PermissionBindingConfig,
    PlatformBindingConfig,
    RealtimeBindingConfig,
    SecretsBinding,
    ServicesBindingConfig,
    StorageBindingConfig,
    VectorBindingConfig,
    with_hooks,
)
from batten.contracts import Execution, ExecutionScope


class _Scoped(Protocol):
    def scope_active(self, scope: ExecutionScope) -> bool: ...


class LateGate:
    """Lets capabilities be built before the host they ask about: call `bind` once the host
    exists. Until then no scope is active."""

    def __init__(self) -> None:
        self._host: _Scoped | None = None

    def bind(self, host: _Scoped) -> None:
        self._host = host

    def scope_active(self, scope: ExecutionScope) -> bool:
        return self._host is not None and self._host.scope_active(scope)


@dataclass(frozen=True)
class CapabilityBindings:
    """Every operator binding a host may supply; `None` means the host offers none."""

    secrets: SecretsBinding | None = None
    egress: EgressBinding | None = None
    ontology: OntologyBindingConfig | None = None
    jobs: JobsBindingConfig | None = None
    notify: NotifyBindingConfig | None = None
    graph: GraphBindingConfig | None = None
    realtime: RealtimeBindingConfig | None = None
    governed: GovernedBindingConfig | None = None
    model: ModelBindingConfig | None = None
    vector: VectorBindingConfig | None = None
    messaging: MessagingBindingConfig | None = None
    platform: PlatformBindingConfig | None = None
    services: ServicesBindingConfig | None = None
    permissions: PermissionBindingConfig | None = None
    browser: BrowserBindingConfig | None = None
    executables: ExecutablesBindingConfig | None = None
    storage: StorageBindingConfig | None = None
    people: PeopleBindingConfig | None = None
    batch_tables: BatchTablesBindingConfig | None = None
    directory: DirectoryBindingConfig | None = None
    invitations: InvitationsBindingConfig | None = None


@dataclass(frozen=True)
class Composition:
    """The built capabilities and the execution to give the host (hooked when hooks exist)."""

    capabilities: HostCapabilities
    execution: Execution


def compose(
    gate: LateGate,
    capture: Capture,
    settings: Mapping[str, object],
    bindings: CapabilityBindings,
    execution: Execution,
    hooks: Mapping[str, Hook],
    operations: Collection[str],
) -> Composition:
    """Build `HostCapabilities` (refusing declared settings the bindings cannot admit) and
    wrap `execution` with `hooks`. A hook must name an operation the host admits."""
    if not set(hooks) <= set(operations):
        raise ValueError("hook names an operation the host does not admit")
    capabilities = HostCapabilities(
        gate,
        capture,
        settings,
        secrets=bindings.secrets,
        egress=bindings.egress,
        ontology=bindings.ontology,
        jobs=bindings.jobs,
        notify=bindings.notify,
        graph=bindings.graph,
        realtime=bindings.realtime,
        governed=bindings.governed,
        model=bindings.model,
        vector=bindings.vector,
        messaging=bindings.messaging,
        platform=bindings.platform,
        services=bindings.services,
        permissions=bindings.permissions,
        browser=bindings.browser,
        executables=bindings.executables,
        storage=bindings.storage,
        people=bindings.people,
        batch_tables=bindings.batch_tables,
        directory=bindings.directory,
        invitations=bindings.invitations,
    )
    wrapped = with_hooks(execution, hooks, capabilities) if hooks else execution
    return Composition(capabilities, wrapped)


__all__ = ["CapabilityBindings", "Composition", "LateGate", "compose"]
