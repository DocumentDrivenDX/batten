"""Declared requirements, messages, receipts and the error type (CONTRACT-007)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
INTERFACE = "batten.messaging.channels/1"
OPERATIONS = frozenset({
    "publish",
    "lookup",
    "stage",
    "receive",
    "ack",
    "retry",
    "reject",
    "extend",
})
FEATURES = frozenset({
    "fanout",
    "idempotent_publish",
    "delayed_retry",
    "extend_visibility",
    "transactional_publish",
})
CODES = frozenset({
    "invalid_request", "payload_unsupported", "payload_invalid", "denied", "unsupported",
    "id_conflict", "lease_lost", "settlement_conflict", "limit_exceeded",
    "transaction_invalid", "binding_changed", "unavailable", "timeout", "io_failure",
})  # fmt: skip


class MessagingError(Exception):
    """A refusal with a schema `error` code. `effect` is `none` only when nothing changed.
    It never carries a payload, header, receipt string or native exception text."""

    def __init__(self, code: str, effect: str = "none", incident_id: str = "") -> None:
        code = code if code in CODES else "unsupported"  # e.g. capability_unavailable
        super().__init__(code)
        self.code, self.effect, self.incident_id = code, effect, incident_id


@dataclass(frozen=True)
class Requirement:
    resource: str
    mode: str
    subscriptions: tuple[str, ...]
    profiles: tuple[str, ...]
    operations: frozenset[str]
    features: frozenset[str]


@dataclass(frozen=True)
class Limits:
    """Finite host bounds; a subset of `messaging.schema.json` `limits`."""

    max_payload_bytes: int = 262_144
    max_header_bytes: int = 4096
    max_headers: int = 32
    max_batch: int = 50
    max_wait_ms: int = 10_000
    max_visibility_ms: int = 300_000
    max_claim_lifetime_ms: int = 900_000
    max_attempts: int = 5
    max_retry_delay_ms: int = 3_600_000
    max_pending_bytes: int = 67_108_864
    message_retention_ms: int = 604_800_000
    dedup_ms: int = 86_400_000
    recovery_ms: int = 86_400_000
    max_inflight_per_owner: int = 1000  # leased deliveries per (resource, subscription)
    terminal_retention_ms: int = 2_592_000_000  # how long `maintain` keeps settled rows

    def __post_init__(self) -> None:
        values = [getattr(self, name) for name in self.__dataclass_fields__]
        ordered = (
            self.max_visibility_ms
            <= self.max_claim_lifetime_ms
            <= self.message_retention_ms
            and self.dedup_ms <= self.message_retention_ms
            and self.recovery_ms <= self.terminal_retention_ms
        )
        if not all(type(v) is int and v >= 1 for v in values) or not ordered:
            raise MessagingError("invalid_request")


@dataclass(frozen=True)
class EncodedPayload:
    profile: str
    body: bytes


@dataclass(frozen=True)
class OutgoingMessage:
    message_id: str
    payload: EncodedPayload
    headers: Mapping[str, str] = field(default_factory=dict)
    correlation_id: str | None = None
    causation_id: str | None = None


@dataclass(frozen=True)
class PublicationReceipt:
    message_id: str
    accepted_at: datetime
    deduplicated: bool
    dedup_until: datetime | None


@dataclass(frozen=True)
class Delivery:
    message: OutgoingMessage
    subscription: str
    delivery_id: str
    receipt: str = field(repr=False)
    attempt: int | None
    published_at: datetime
    visible_until: datetime


@dataclass(frozen=True)
class SettlementReceipt:
    delivery_id: str
    state: str
    settled_at: datetime


@dataclass(frozen=True)
class LeaseReceipt:
    delivery_id: str
    visible_until: datetime


def _ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        raise MessagingError("invalid_request")
    found = tuple(value)
    if not all(isinstance(v, str) and ID.fullmatch(v) for v in found):
        raise MessagingError("invalid_request")
    if len(set(found)) != len(found):
        raise MessagingError("invalid_request")
    return tuple(str(v) for v in found)


def _requirement(item: object) -> Requirement:
    keys = {
        "interface",
        "resource",
        "mode",
        "subscriptions",
        "profiles",
        "operations",
        "features",
    }
    if not isinstance(item, Mapping) or set(item) != keys:
        raise MessagingError("invalid_request")
    resource, mode = item["resource"], item["mode"]
    if item["interface"] != INTERFACE or mode not in ("queue", "topic"):
        raise MessagingError("invalid_request")
    if not isinstance(resource, str) or not ID.fullmatch(resource):
        raise MessagingError("invalid_request")
    subs, profiles = _ids(item["subscriptions"]), _ids(item["profiles"])
    operations, raw = set(_ids(item["operations"])), item["features"]
    features = (
        set(raw) if isinstance(raw, Sequence) and not isinstance(raw, str) else None
    )
    if features is None or len(features) != len(raw) or not features <= FEATURES:
        raise MessagingError("invalid_request")
    if not operations <= OPERATIONS or (mode == "queue" and subs != ("work",)):
        raise MessagingError("invalid_request")
    if mode == "topic" and len(subs) > 1 and "fanout" not in features:
        raise MessagingError("invalid_request")
    return Requirement(
        resource, str(mode), subs, profiles, frozenset(operations), frozenset(features)
    )


def parse_requirements(settings: object) -> tuple[Requirement, ...]:
    """Validate `settings.messaging`: one requirement object per resource."""
    if not isinstance(settings, Sequence) or isinstance(settings, (str, bytes)):
        raise MessagingError("invalid_request")
    found = tuple(_requirement(item) for item in settings)
    if len({r.resource for r in found}) != len(found):
        raise MessagingError("invalid_request")
    return found
