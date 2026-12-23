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
    bindings: Mapping[str, str]
    source: SecretSource


@dataclass(frozen=True)
class OntologyBindingConfig:
    backend: OntologyBackend


@dataclass(frozen=True)
class RealtimeBindingConfig:
    broker: Broker


@dataclass(frozen=True)
class GovernedBindingConfig:
    executor: Executor
    credentials: Credentials


@dataclass(frozen=True)
class GraphBindingConfig:
    backend: GraphBackend


@dataclass(frozen=True)
class JobsBindingConfig:
    backend: JobsBackend


@dataclass(frozen=True)
class NotifyBindingConfig:
    channels: Mapping[str, ChannelBinding]
    directory: Directory
    ledger: SendLedger = field(default_factory=MemorySendLedger)


class PersonTokens(Protocol):
    """The signed-in person's own token for another service (CONTRACT-017)."""

    async def token(self, actor: Actor, audience: str, host: str) -> str | None: ...


@dataclass(frozen=True)
class EgressBinding:
    transport: Transport
    caps: Caps = Caps()
    person: PersonTokens | None = None
    rates: FetchRate = field(default_factory=FetchRate)


@dataclass(frozen=True)
class ModelBindingConfig:
    aliases: Mapping[str, AliasBinding]
    spend: SpendStore = field(default_factory=Spend)


@dataclass(frozen=True)
class VectorBindingConfig:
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
    store: Store
    codecs: Mapping[str, PayloadCodec]
    reason_codes: frozenset[str]
    limits: MessagingLimits = MessagingLimits()
    features: frozenset[str] = SUPPORTED_FEATURES


@dataclass(frozen=True)
class StorageBindingConfig:
    resources: Mapping[str, StorageProvider]
