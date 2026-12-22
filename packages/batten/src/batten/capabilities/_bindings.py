"""Operator bindings: what a host supplies for each declared capability."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from batten.contracts import Actor
from batten.governed import Credentials, Executor
from batten.graph import Backend as GraphBackend
from batten.jobs import Backend as JobsBackend
from batten.messaging import Limits as MessagingLimits
from batten.messaging import PayloadCodec, Store
from batten.model import AliasBinding, Spend, SpendStore
from batten.network.egress import Caps, FetchRate, Transport
from batten.notify import ChannelBinding, Directory, SendLedger
from batten.notify.memory import MemorySendLedger
from batten.ontology import Backend as OntologyBackend
from batten.realtime import Broker
from batten.secrets import SecretSource
from batten.storage import StorageProvider
from batten.vector import Backend as VectorBackend
from batten.vector import Limits as VectorLimits


@dataclass(frozen=True)
class SecretsBinding:
    """Operator configuration: purpose to source key, and the source itself."""

    bindings: Mapping[str, str]
    source: SecretSource


@dataclass(frozen=True)
class OntologyBindingConfig:
    backend: OntologyBackend


@dataclass(frozen=True)
class RealtimeBindingConfig:
    """Operator configuration: the broker that fans messages out to connected viewers."""

    broker: Broker


@dataclass(frozen=True)
class GovernedBindingConfig:
    """Operator configuration: the platform and how a person's own credential is found."""

    executor: Executor
    credentials: Credentials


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
    ledger: SendLedger = field(default_factory=MemorySendLedger)


class PersonTokens(Protocol):
    """The signed-in person's own token for another service (CONTRACT-017)."""

    async def token(self, actor: Actor, audience: str, host: str) -> str | None:
        """`actor`'s token for `audience`, to send to `host` only. None when the actor is not
        a signed-in person or there is no token for that audience."""
        ...


@dataclass(frozen=True)
class EgressBinding:
    """Operator configuration. Without `person`, a connection that asks for the signed-in
    person's token is refused at admission. `rates` counts public fetches across invocations."""

    transport: Transport
    caps: Caps = Caps()
    person: PersonTokens | None = None
    rates: FetchRate = field(default_factory=FetchRate)


@dataclass(frozen=True)
class ModelBindingConfig:
    """Operator configuration: the model, provider and budget behind each declared alias."""

    aliases: Mapping[str, AliasBinding]
    spend: SpendStore = field(default_factory=Spend)


@dataclass(frozen=True)
class VectorBindingConfig:
    """Operator configuration: where vectors are stored and the caps on a call."""

    backend: VectorBackend
    limits: VectorLimits = VectorLimits()


SUPPORTED_FEATURES = frozenset({
    "fanout",
    "idempotent_publish",
    "delayed_retry",
    "extend_visibility",
})


@dataclass(frozen=True)
class MessagingBindingConfig:
    """Operator configuration: the store, a codec per payload profile, bounds and reasons."""

    store: Store
    codecs: Mapping[str, PayloadCodec]
    reason_codes: frozenset[str]
    limits: MessagingLimits = MessagingLimits()
    features: frozenset[str] = SUPPORTED_FEATURES


@dataclass(frozen=True)
class StorageBindingConfig:
    """Operator configuration: the provider behind each declared storage resource.

    The host owns each provider's lifecycle: `await prepare()` before serving, `aclose()` at
    shutdown. Admission reads `profile` and does no I/O."""

    resources: Mapping[str, StorageProvider]
