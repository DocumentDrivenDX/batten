"""Per-invocation clients: a capability's declared specs, its binding and a live scope."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from batten.contracts import Actor, ExecutionScope
from batten.governed import (
    Catalog,
    GovernedError,
    SourceSpec,
    StatementSpec,
    create_catalog,
)
from batten.graph import Graph, GraphError, GraphSpec, create_graph
from batten.jobs import Jobs, JobsError, JobSpec, ScheduleSpec, create_jobs
from batten.messaging import Messaging, MessagingError, Requirement, create_messaging
from batten.model import AliasSpec, ModelError, Models, create_models
from batten.network.egress import Authority as EgressAuthority
from batten.network.egress import ConnectionSpec, Egress, create_egress
from batten.notify import ChannelSpec, Notifications, NotifyError, create_notify
from batten.ontology import Ontology, OntologyError, OntologySpec, create_ontology
from batten.realtime import ChannelSpec as RealtimeSpec
from batten.realtime import Realtime, RealtimeError, create_realtime
from batten.secrets import Secrets
from batten.vector import CollectionSpec, VectorError, Vectors, create_vectors

from ._authority import Capture, ScopeAuthority, ScopeGate
from ._bindings import (
    EgressBinding,
    GovernedBindingConfig,
    GraphBindingConfig,
    JobsBindingConfig,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    OntologyBindingConfig,
    RealtimeBindingConfig,
    VectorBindingConfig,
)
from ._permissions import PermissionRuntime

UNAVAILABLE = "capability_unavailable"


def egress(
    specs: Sequence[ConnectionSpec],
    binding: EgressBinding | None,
    secrets: Secrets | None,
    authority: EgressAuthority | None,
    gate: Callable[[], bool],
    rules: PermissionRuntime,
    actor: Actor | None,
) -> Egress:
    """`actor` is whose token a connection may carry; None at admission, when nobody asks.
    `rules` asks the ledger, when one is bound, before every request and every fetch."""
    if binding is None:
        return Egress({})
    tokens = binding.person

    async def person(audience: str, host: str) -> str | None:
        if tokens is None or actor is None or actor.kind != "person":
            return None
        return await tokens.token(actor, audience, host)

    return create_egress(
        specs,
        binding.transport,
        binding.caps,
        secrets,
        authority,
        gate,
        rules.egress_permit,
        None if tokens is None else person,
        rules.public_permit,
        binding.rates,
    )


def vectors(
    specs: Sequence[CollectionSpec],
    binding: VectorBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Vectors:
    if binding is None or not specs:
        raise VectorError(UNAVAILABLE)
    authority = ScopeAuthority(gate, scope, capture, VectorError)
    return create_vectors(
        specs, binding.backend, binding.limits, scope.principal, authority
    )


def models(
    specs: Sequence[AliasSpec],
    binding: ModelBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Models:
    if binding is None or not specs:
        raise ModelError(UNAVAILABLE)
    authority = ScopeAuthority(gate, scope, capture, ModelError)
    return create_models(
        specs, binding.aliases, binding.spend, scope.principal, authority
    )


def catalog(
    specs: Sequence[SourceSpec],
    statements: Sequence[StatementSpec],
    binding: GovernedBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Catalog:
    if binding is None or not specs:
        raise GovernedError(UNAVAILABLE)
    authority = ScopeAuthority(gate, scope, capture, GovernedError)
    return create_catalog(
        specs,
        binding.executor,
        binding.credentials,
        scope.principal,
        authority,
        statements,
    )


def realtime(
    specs: Sequence[RealtimeSpec],
    binding: RealtimeBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Realtime:
    if binding is None or not specs:
        raise RealtimeError(UNAVAILABLE)
    authority = ScopeAuthority(gate, scope, capture, RealtimeError)
    return create_realtime(binding.broker, scope.principal, authority)


def graph(
    spec: GraphSpec | None,
    binding: GraphBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Graph:
    if spec is None or binding is None:
        raise GraphError(UNAVAILABLE)
    authority = ScopeAuthority(gate, scope, capture, GraphError)
    return create_graph(spec, binding.backend, scope.principal, authority)


def notify(
    specs: Sequence[ChannelSpec],
    binding: NotifyBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Notifications:
    if binding is None:
        raise NotifyError(UNAVAILABLE)
    authority = ScopeAuthority(gate, scope, capture, NotifyError)
    return create_notify(
        specs,
        binding.channels,
        binding.directory,
        binding.ledger,
        scope.principal,
        authority,
    )


def messaging(
    specs: Sequence[Requirement],
    binding: MessagingBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Messaging:
    if binding is None or not specs:
        raise MessagingError("unsupported")
    authority = ScopeAuthority(
        gate, scope, capture, lambda code, detail="": MessagingError("denied")
    )
    return create_messaging(
        specs,
        binding.store,
        binding.codecs,
        binding.limits,
        binding.reason_codes,
        scope.principal,
        authority,
    )


def ontology(
    spec: OntologySpec | None,
    binding: OntologyBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Ontology:
    if spec is None or binding is None:
        raise OntologyError("unknown_ontology_item")
    authority = ScopeAuthority(gate, scope, capture, OntologyError)
    return create_ontology(spec, binding.backend, scope.principal, authority)


def jobs(
    specs: tuple[tuple[JobSpec, ...], tuple[ScheduleSpec, ...]],
    binding: JobsBindingConfig | None,
    scope: ExecutionScope,
    gate: ScopeGate,
    capture: Capture,
) -> Jobs:
    if binding is None:
        raise JobsError(UNAVAILABLE)
    authority = ScopeAuthority(gate, scope, capture, JobsError)
    return create_jobs(*specs, binding.backend, scope.principal, authority)
