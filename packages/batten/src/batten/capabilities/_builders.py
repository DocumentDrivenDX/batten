from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, NoReturn, TypeVar, cast

from batten.browser import Browser
from batten.contracts import (
    Actor,
    CapabilityRefusal,
    CapabilityUnavailableError,
    ExecutionScope,
)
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
from batten.model import AliasSpec, Completion, ModelError, Models, create_models
from batten.network.egress import Authority as EgressAuthority
from batten.network.egress import ConnectionSpec, Egress, create_egress
from batten.notify import (
    ChannelSpec,
    Notifications,
    NotifyError,
    Receipt,
    create_notify,
)
from batten.ontology import Ontology, OntologyError, OntologySpec, create_ontology
from batten.platform import Assets
from batten.realtime import ChannelSpec as RealtimeSpec
from batten.realtime import Realtime, RealtimeError, create_realtime
from batten.secrets import Secret, Secrets
from batten.services import Services
from batten.vector import CollectionSpec, VectorError, Vectors, create_vectors

from ._authority import Capture, ScopeAuthority, ScopeGate
from ._availability import Availability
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
from ._people import Person
from ._permissions import PermissionRuntime
from ._storage import ScopedClients

UNAVAILABLE = "capability_unavailable"
_T = TypeVar("_T")


class _UnavailableNamedClient:
    def __init__(self, availability: Availability, refusal: CapabilityRefusal) -> None:
        self._availability, self._refusal = availability, refusal

    def _refuse(self, id: str) -> NoReturn:
        cap = self._refusal.capability
        refusal = self._availability.unavailable_reason(cap, id) or self._refusal
        raise CapabilityUnavailableError(cap, id, refusal.reason)

    alias = source = statement = tool = collection = job = schedule = _refuse

    def channel(self, id: str = "", *, resource: str = "") -> NoReturn:
        self._refuse(id or resource)

    def connection(self, ident: str) -> NoReturn:
        self._refuse(ident)

    async def resolve(self, purpose: str = "", *, requirement: str = "") -> NoReturn:
        self._refuse(purpose or requirement)

    def __getattr__(self, name: str) -> NoReturn:
        refusal = self._refusal
        raise CapabilityUnavailableError(
            refusal.capability, refusal.name, refusal.reason
        )


class _ContextBase(ScopedClients[Any]):
    def __init__(self, owner: Any, scope: ExecutionScope) -> None:
        super().__init__(owner, scope)

    def available(self, capability: str, name: str | None = None) -> bool:
        return bool(self._owner.available(capability, name))

    def unavailable_reason(
        self, capability: str, name: str | None = None
    ) -> CapabilityRefusal | None:
        return self._owner.unavailable_reason(capability, name)

    def _once(self, name: str, build: Callable[[ExecutionScope], _T]) -> _T:
        availability: Availability = self._owner._availability
        refusal = availability.multiple_refusals(name)
        if refusal is not None:
            return super()._once(
                name, lambda _: cast(_T, _UnavailableNamedClient(availability, refusal))
            )
        availability.check_accessor(name)
        return super()._once(name, build)

    async def person(self, subject: str) -> Person | None:
        self._owner._availability.check_accessor("people")
        return await super().person(subject)


class InvocationContext(_ContextBase):
    def services(self) -> Services:
        return self._once("services", self._owner.service_binding.build)

    def assets(self) -> Assets:
        return self._once("assets", self._owner.platform.build)

    def messaging(self) -> Messaging:
        return self._once("messaging", self._owner.build_messaging)

    def browser(self) -> Browser:
        return self._once("browser", self._owner.browser.build)

    def vectors(self) -> Vectors:
        return self._once("vectors", self._owner.build_vectors)

    def models(self) -> Models:
        return self._once("models", self._owner.build_models)

    def catalog(self) -> Catalog:
        return self._once("catalog", self._owner.build_catalog)

    def realtime(self) -> Realtime:
        return self._once("realtime", self._owner.build_realtime)

    def graph(self) -> Graph:
        return self._once("graph", self._owner.build_graph)

    def notify(self) -> Notifications:
        return self._once("notify", self._owner.build_notify)

    def jobs(self) -> Jobs:
        return self._once("jobs", self._owner.build_jobs)

    def ontology(self) -> Ontology:
        return self._once("ontology", self._owner.build_ontology)

    def secrets(self) -> Secrets:
        return self._once("secrets", self._owner.build_secrets)

    def egress(self) -> Egress:
        return self._once(
            "egress", lambda scope: self._owner.build_egress(scope, self.secrets())
        )


def egress(
    specs: Sequence[ConnectionSpec],
    binding: EgressBinding | None,
    secrets: Secrets | None,
    authority: EgressAuthority | None,
    gate: Callable[[], bool],
    rules: PermissionRuntime,
    actor: Actor | None,
) -> Egress:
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


class OptionalModels:
    def __init__(self, inner: Models, refused: Mapping[str, str]) -> None:
        self._inner, self._refused = inner, dict(refused)

    def alias(self, id: str) -> Any:
        if id in self._refused:
            raise CapabilityUnavailableError("model", id, self._refused[id])
        return self._inner.alias(id)

    async def complete(
        self,
        spec: AliasSpec,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object] | None,
        max_tokens: int | None,
    ) -> Completion:
        if spec.id in self._refused:
            raise CapabilityUnavailableError("model", spec.id, self._refused[spec.id])
        return await self._inner.complete(spec, messages, schema, max_tokens)


class OptionalNotifications:
    def __init__(self, inner: Notifications, refused: Mapping[str, str]) -> None:
        self._inner, self._refused = inner, dict(refused)

    def channel(self, id: str) -> Any:
        if id in self._refused:
            raise CapabilityUnavailableError("channels", id, self._refused[id])
        return self._inner.channel(id)

    async def send(
        self,
        spec: ChannelSpec,
        recipient: str,
        template: str,
        values: Mapping[str, object],
        key: str,
    ) -> Receipt:
        if spec.id in self._refused:
            raise CapabilityUnavailableError(
                "channels", spec.id, self._refused[spec.id]
            )
        return await self._inner.send(spec, recipient, template, values, key)


class OptionalSecrets:
    def __init__(self, inner: Secrets, refused: Mapping[str, str]) -> None:
        self._inner, self._refused = inner, dict(refused)

    async def resolve(self, purpose: str) -> Secret:
        if purpose in self._refused:
            raise CapabilityUnavailableError("secrets", purpose, self._refused[purpose])
        return await self._inner.resolve(purpose)
