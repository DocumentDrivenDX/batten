"""Per-invocation clients: a capability's declared specs, its binding and a live scope."""

from __future__ import annotations

from collections.abc import Sequence

from batten.contracts import ExecutionScope
from batten.governed import (
    Catalog,
    GovernedError,
    SourceSpec,
    StatementSpec,
    create_catalog,
)
from batten.graph import Graph, GraphError, GraphSpec, create_graph
from batten.messaging import Messaging, MessagingError, Requirement, create_messaging
from batten.model import AliasSpec, ModelError, Models, create_models
from batten.notify import ChannelSpec, Notifications, NotifyError, create_notify
from batten.realtime import ChannelSpec as RealtimeSpec
from batten.realtime import Realtime, RealtimeError, create_realtime
from batten.vector import CollectionSpec, VectorError, Vectors, create_vectors

from ._authority import Capture, ScopeAuthority, ScopeGate
from ._bindings import (
    GovernedBindingConfig,
    GraphBindingConfig,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    RealtimeBindingConfig,
    VectorBindingConfig,
)

UNAVAILABLE = "capability_unavailable"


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
