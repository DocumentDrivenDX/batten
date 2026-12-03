"""Host wiring for `batten.secrets/1` and `batten.network.egress/1`.

A host admits an application's declared settings against its bindings once, then hands
each invocation a context whose resolver and connections are bound to that invocation's
live scope and write their audit through the host's required capture.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import Actor, ExecutionScope
from batten.graph import (
    Backend as GraphBackend,
)
from batten.graph import (
    Graph,
    GraphError,
    GraphSpec,
    create_graph,
    parse_graph,
)
from batten.jobs import (
    Backend as JobsBackend,
)
from batten.jobs import (
    Jobs,
    JobsError,
    JobSpec,
    ScheduleSpec,
    create_jobs,
    parse_jobs,
    parse_schedules,
)
from batten.network.egress import (
    Authority as EgressAuthority,
)
from batten.network.egress import (
    Caps,
    Egress,
    EgressError,
    Transport,
    create_egress,
    parse_connections,
)
from batten.notify import (
    ChannelBinding,
    ChannelSpec,
    Directory,
    Ledger,
    Notifications,
    NotifyError,
    create_notify,
    parse_channels,
)
from batten.ontology import (
    Backend as OntologyBackend,
)
from batten.ontology import (
    Ontology,
    OntologyError,
    OntologySpec,
    create_ontology,
    parse_ontology,
)
from batten.secrets import (
    Secrets,
    SecretsError,
    SecretSource,
    create_secrets,
    parse_requirements,
)

from ._hooks import (
    Context,
    ContextFactory,
    Hook,
    HookedExecution,
    Proceed,
    with_hooks,
)

SETTINGS_KEYS = frozenset({
    "secrets",
    "connections",
    "ontology",
    "jobs",
    "schedules",
    "channels",
    "graph_data",
})


class ScopeGate(Protocol):
    """Answers whether a scope's lease is still live; `batten.runtime.Host` does."""

    def scope_active(self, scope: ExecutionScope) -> bool: ...


class Capture(Protocol):
    """The host's required audit capture (`batten.contracts.Observations`)."""

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None: ...


@dataclass(frozen=True)
class SecretsBinding:
    """Operator configuration: purpose to source key, and the source itself."""

    bindings: Mapping[str, str]
    source: SecretSource


@dataclass(frozen=True)
class OntologyBindingConfig:
    backend: OntologyBackend


@dataclass(frozen=True)
class GraphBindingConfig:
    """Operator configuration: where the graph is stored."""

    backend: GraphBackend


@dataclass(frozen=True)
class JobsBindingConfig:
    """Operator configuration: where runs are stored or sent."""

    backend: JobsBackend


@dataclass(frozen=True)
class NotifyBindingConfig:
    """Operator configuration: a backend and templates per channel, and who can be reached."""

    channels: Mapping[str, ChannelBinding]
    directory: Directory
    ledger: Ledger = Ledger()


@dataclass(frozen=True)
class EgressBinding:
    transport: Transport
    caps: Caps = Caps()


class _OntologyAuthority:
    def __init__(self, gate: ScopeGate, scope: ExecutionScope, capture: Capture):
        self._gate, self._scope, self._capture = gate, scope, capture

    async def check(self, operation: str) -> None:
        if not self._gate.scope_active(self._scope):
            raise OntologyError("permission_denied", operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, operation, scope.request_id, outcome, mutation
        )


class _JobsAuthority:
    def __init__(self, gate: ScopeGate, scope: ExecutionScope, capture: Capture):
        self._gate, self._scope, self._capture = gate, scope, capture

    async def check(self, operation: str) -> None:
        if not self._gate.scope_active(self._scope):
            raise JobsError("permission_denied", operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, operation, scope.request_id, outcome, mutation
        )


class _NotifyAuthority:
    def __init__(self, gate: ScopeGate, scope: ExecutionScope, capture: Capture):
        self._gate, self._scope, self._capture = gate, scope, capture

    async def check(self, operation: str) -> None:
        if not self._gate.scope_active(self._scope):
            raise NotifyError("permission_denied", operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, operation, scope.request_id, outcome, mutation
        )


class _GraphAuthority:
    def __init__(self, gate: ScopeGate, scope: ExecutionScope, capture: Capture):
        self._gate, self._scope, self._capture = gate, scope, capture

    async def check(self, operation: str) -> None:
        if not self._gate.scope_active(self._scope):
            raise GraphError("permission_denied", operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, operation, scope.request_id, outcome, mutation
        )


class _NoSource:
    async def read(self, key: str) -> str | None:
        return None


class _SecretsAuthority:
    def __init__(self, gate: ScopeGate, scope: ExecutionScope, capture: Capture):
        self._gate, self._scope, self._capture = gate, scope, capture

    async def check(self, purpose: str) -> None:
        if not self._gate.scope_active(self._scope):
            raise SecretsError("permission_denied", purpose)

    async def observe(self, purpose: str, outcome: str) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal, f"secret:{purpose}", scope.request_id, outcome, False
        )


class _EgressAuthority:
    def __init__(self, scope: ExecutionScope, capture: Capture):
        self._scope, self._capture = scope, capture

    async def observe(
        self, connection: str, method: str, status: int | str, duration_ms: int
    ) -> None:
        scope = self._scope
        await self._capture.capture(
            scope.principal,
            f"egress:{connection}",
            scope.request_id,
            f"{method} {status}",
            method != "GET",
        )


class InvocationContext:
    """Satisfies `SecretsContext` and `EgressContext` for one live scope."""

    def __init__(self, owner: HostCapabilities, scope: ExecutionScope):
        self._owner, self._scope = owner, scope
        self._secrets: Secrets | None = None
        self._egress: Egress | None = None
        self._ontology: Ontology | None = None
        self._jobs: Jobs | None = None
        self._notify: Notifications | None = None
        self._graph: Graph | None = None

    def graph(self) -> Graph:
        if self._graph is None:
            self._graph = self._owner.build_graph(self._scope)
        return self._graph

    def notify(self) -> Notifications:
        if self._notify is None:
            self._notify = self._owner.build_notify(self._scope)
        return self._notify

    def jobs(self) -> Jobs:
        if self._jobs is None:
            self._jobs = self._owner.build_jobs(self._scope)
        return self._jobs

    def ontology(self) -> Ontology:
        if self._ontology is None:
            self._ontology = self._owner.build_ontology(self._scope)
        return self._ontology

    def secrets(self) -> Secrets:
        if self._secrets is None:
            self._secrets = self._owner.build_secrets(self._scope)
        return self._secrets

    def egress(self) -> Egress:
        if self._egress is None:
            self._egress = self._owner.build_egress(self._scope, self.secrets())
        return self._egress


class HostCapabilities:
    """Admit declared settings against bindings, then issue per-invocation contexts."""

    def __init__(
        self,
        gate: ScopeGate,
        capture: Capture,
        settings: Mapping[str, object],
        *,
        secrets: SecretsBinding | None = None,
        egress: EgressBinding | None = None,
        ontology: OntologyBindingConfig | None = None,
        jobs: JobsBindingConfig | None = None,
        notify: NotifyBindingConfig | None = None,
        graph: GraphBindingConfig | None = None,
    ) -> None:
        if not set(settings) <= SETTINGS_KEYS:
            raise ValueError("unknown capability setting")
        self._gate, self._capture = gate, capture
        self._requirements = parse_requirements(settings.get("secrets", ()))
        self._specs = parse_connections(settings.get("connections", ()))
        self._secrets_binding, self._egress_binding = secrets, egress
        self._ontology_binding = ontology
        self._jobs_binding = jobs
        self._notify_binding = notify
        self._graph_binding = graph
        self._graph_spec: GraphSpec | None = (
            parse_graph(settings["graph_data"]) if "graph_data" in settings else None
        )
        self._channel_specs: tuple[ChannelSpec, ...] = (
            parse_channels(settings["channels"]) if "channels" in settings else ()
        )
        self._job_specs: tuple[JobSpec, ...] = parse_jobs(settings.get("jobs", ()))
        self._schedule_specs: tuple[ScheduleSpec, ...] = parse_schedules(
            settings.get("schedules", ())
        )
        self._ontology_spec: OntologySpec | None = (
            parse_ontology(settings["ontology"]) if "ontology" in settings else None
        )
        self._admit()

    def _admit(self) -> None:
        binding = self._secrets_binding
        probe = create_secrets(
            self._requirements,
            binding.bindings if binding else {},
            binding.source if binding else _NoSource(),
        )
        if self._ontology_spec is not None and self._ontology_binding is None:
            raise OntologyError("capability_unavailable")
        if (self._job_specs or self._schedule_specs) and self._jobs_binding is None:
            raise JobsError("capability_unavailable")
        self._admit_channels()
        if self._graph_spec is not None and self._graph_binding is None:
            raise GraphError("capability_unavailable")
        if self._specs and self._egress_binding is None:
            raise EgressError("capability_unavailable", self._specs[0].id)
        if self._egress_binding is not None:
            self._connections(probe, None, lambda: True)

    def _admit_channels(self) -> None:
        if not self._channel_specs:
            return
        binding = self._notify_binding
        if binding is None:
            raise NotifyError("capability_unavailable")
        for spec in self._channel_specs:
            bound = binding.channels.get(spec.id)
            if bound is None or not set(spec.templates) <= set(bound.templates):
                raise NotifyError("capability_unavailable", spec.id)

    def build_graph(self, scope: ExecutionScope) -> Graph:
        spec, binding = self._graph_spec, self._graph_binding
        if spec is None or binding is None:
            raise GraphError("capability_unavailable")
        return create_graph(
            spec,
            binding.backend,
            scope.principal,
            _GraphAuthority(self._gate, scope, self._capture),
        )

    def build_notify(self, scope: ExecutionScope) -> Notifications:
        binding = self._notify_binding
        if binding is None:
            raise NotifyError("capability_unavailable")
        return create_notify(
            self._channel_specs,
            binding.channels,
            binding.directory,
            binding.ledger,
            scope.principal,
            _NotifyAuthority(self._gate, scope, self._capture),
        )

    def build_ontology(self, scope: ExecutionScope) -> Ontology:
        spec, binding = self._ontology_spec, self._ontology_binding
        if spec is None or binding is None:
            raise OntologyError("unknown_ontology_item")
        return create_ontology(
            spec,
            binding.backend,
            scope.principal,
            _OntologyAuthority(self._gate, scope, self._capture),
        )

    @property
    def job_specs(self) -> tuple[JobSpec, ...]:
        return self._job_specs

    @property
    def schedule_specs(self) -> tuple[ScheduleSpec, ...]:
        return self._schedule_specs

    def build_jobs(self, scope: ExecutionScope) -> Jobs:
        binding = self._jobs_binding
        if binding is None:
            raise JobsError("capability_unavailable")
        return create_jobs(
            self._job_specs,
            self._schedule_specs,
            binding.backend,
            scope.principal,
            _JobsAuthority(self._gate, scope, self._capture),
        )

    def context(self, scope: ExecutionScope) -> InvocationContext:
        return InvocationContext(self, scope)

    def build_secrets(self, scope: ExecutionScope) -> Secrets:
        binding = self._secrets_binding
        return create_secrets(
            self._requirements,
            binding.bindings if binding else {},
            binding.source if binding else _NoSource(),
            _SecretsAuthority(self._gate, scope, self._capture),
        )

    def build_egress(self, scope: ExecutionScope, secrets: Secrets) -> Egress:
        return self._connections(
            secrets,
            _EgressAuthority(scope, self._capture),
            lambda: self._gate.scope_active(scope),
        )

    def _connections(
        self,
        secrets: Secrets | None,
        authority: EgressAuthority | None,
        gate: Callable[[], bool],
    ) -> Egress:
        binding = self._egress_binding
        if binding is None:
            return Egress({})
        return create_egress(
            self._specs, binding.transport, binding.caps, secrets, authority, gate
        )


__all__ = [
    "Capture",
    "Context",
    "ContextFactory",
    "Hook",
    "HookedExecution",
    "Proceed",
    "EgressBinding",
    "HostCapabilities",
    "InvocationContext",
    "GraphBindingConfig",
    "JobsBindingConfig",
    "NotifyBindingConfig",
    "OntologyBindingConfig",
    "ScopeGate",
    "SecretsBinding",
    "with_hooks",
]
