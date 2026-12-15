"""Client for `batten.messaging.channels/1` (CONTRACT-007): scoped, audited, bounded."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from typing import Protocol, TypeVar

from batten.contracts import Actor, recorded

from ._store import Store
from ._values import (
    ID,
    Delivery,
    EncodedPayload,
    LeaseReceipt,
    Limits,
    MessagingError,
    OutgoingMessage,
    PublicationReceipt,
    Requirement,
    SettlementReceipt,
)

T = TypeVar("T")
HEADER_KEY = ID


class PayloadCodec(Protocol):
    """Host-injected. Encodes, decodes and validates bytes for an exact profile id."""

    async def encode(self, profile: str, value: object) -> bytes: ...

    async def decode(self, profile: str, body: bytes) -> object: ...

    async def validate(self, profile: str, body: bytes) -> None: ...


def _unrecorded(code: str, _operation: str) -> MessagingError:
    """The contract's closed code list has no audit code, so `effect` says what is known."""
    return MessagingError("unavailable", "unknown" if code == "uncertain" else "none")


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


class Payloads:
    def __init__(
        self,
        codecs: Mapping[str, PayloadCodec],
        profiles: frozenset[str],
        limits: Limits,
    ) -> None:
        self._codecs, self._profiles, self._limits = codecs, profiles, limits

    def _codec(self, profile: str) -> PayloadCodec:
        codec = self._codecs.get(profile)
        if profile not in self._profiles or codec is None:
            raise MessagingError("payload_unsupported")
        return codec

    async def encode(self, profile: str, value: object) -> EncodedPayload:
        codec = self._codec(profile)
        try:
            body = await codec.encode(profile, value)
        except MessagingError:
            raise
        except Exception:
            raise MessagingError("payload_invalid") from None
        if len(body) > self._limits.max_payload_bytes:
            raise MessagingError("limit_exceeded")
        return EncodedPayload(profile, body)

    async def decode(self, payload: EncodedPayload) -> object:
        codec = self._codec(payload.profile)
        try:
            return await codec.decode(payload.profile, payload.body)
        except MessagingError:
            raise
        except Exception:
            raise MessagingError("payload_invalid") from None

    async def validate(self, payload: EncodedPayload) -> None:
        codec = self._codec(payload.profile)
        if len(payload.body) > self._limits.max_payload_bytes:
            raise MessagingError("limit_exceeded")
        try:
            await codec.validate(payload.profile, payload.body)
        except MessagingError:
            raise
        except Exception:
            raise MessagingError("payload_invalid") from None


class Messaging:
    """Everything a context needs for one live scope. Holds no I/O until a method runs."""

    def __init__(
        self,
        requirements: Sequence[Requirement],
        store: Store,
        codecs: Mapping[str, PayloadCodec],
        limits: Limits,
        reason_codes: frozenset[str],
        actor: Actor,
        authority: Authority | None = None,
    ) -> None:
        self._requirements = {r.resource: r for r in requirements}
        self._store, self._codecs, self._limits = store, codecs, limits
        self._reasons, self._actor, self._authority = reason_codes, actor, authority

    def channel(self, resource: str) -> Channel:
        found = self._requirements.get(resource)
        if found is None:
            raise MessagingError("denied")
        return Channel(self, found)

    def payloads(self) -> Payloads:
        every = frozenset(p for r in self._requirements.values() for p in r.profiles)
        return Payloads(self._codecs, every, self._limits)

    async def call(
        self,
        requirement: Requirement,
        operation: str,
        label: str,
        work: Callable[[], Awaitable[T]],
        mutation: bool,
    ) -> T:
        name = f"messaging:{operation}:{label}"
        if operation not in requirement.operations:
            if self._authority is not None:
                with suppress(Exception):
                    await self._authority.observe(name, "denied", mutation)
            raise MessagingError("denied")

        async def translated() -> T:
            try:
                return await work()
            except MessagingError:
                raise
            except Exception:
                raise MessagingError(
                    "unavailable", "unknown", uuid.uuid4().hex[:16]
                ) from None

        return await recorded(self._authority, name, mutation, translated, _unrecorded)

    # Operations below are called by Channel and Subscription.

    def validate(self, requirement: Requirement, message: OutgoingMessage) -> None:
        limits = self._limits
        if not isinstance(message, OutgoingMessage) or not ID.fullmatch(
            str(message.message_id)
        ):
            raise MessagingError("invalid_request")
        for link in (message.correlation_id, message.causation_id):
            if link is not None and not ID.fullmatch(str(link)):
                raise MessagingError("invalid_request")
        headers = message.headers
        if not isinstance(headers, Mapping) or len(headers) > limits.max_headers:
            raise MessagingError("invalid_request")
        size = 0
        for key, value in headers.items():
            if not isinstance(key, str) or not HEADER_KEY.fullmatch(key):
                raise MessagingError("invalid_request")
            if not isinstance(value, str):
                raise MessagingError("invalid_request")
            size += len(key.encode()) + len(value.encode("utf-8", "strict"))
        if size > limits.max_header_bytes:
            raise MessagingError("limit_exceeded")
        if message.payload.profile not in requirement.profiles:
            raise MessagingError("payload_unsupported")

    async def publish(
        self, requirement: Requirement, message: OutgoingMessage
    ) -> PublicationReceipt:
        self.validate(requirement, message)
        await self.payloads().validate(message.payload)  # before any effect
        return await self.call(
            requirement,
            "publish",
            requirement.resource,
            lambda: self._store.publish(
                requirement, message, self._actor.subject, self._limits
            ),
            True,
        )

    async def lookup(
        self, requirement: Requirement, message_id: str
    ) -> PublicationReceipt | None:
        if not ID.fullmatch(str(message_id)):
            raise MessagingError("invalid_request")
        return await self.call(
            requirement,
            "lookup",
            requirement.resource,
            lambda: self._store.lookup(requirement, message_id),
            False,
        )

    def reason(self, reason: str) -> str:
        if reason not in self._reasons:
            raise MessagingError("invalid_request")
        return reason

    @property
    def limits(self) -> Limits:
        return self._limits

    @property
    def store(self) -> Store:
        return self._store


def _bounded(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise MessagingError("invalid_request")
    return value


class Channel:
    def __init__(self, owner: Messaging, requirement: Requirement) -> None:
        self._owner, self._requirement = owner, requirement

    async def publish(self, message: OutgoingMessage) -> PublicationReceipt:
        """Durably accept `message` for every declared subscription, or raise."""
        return await self._owner.publish(self._requirement, message)

    async def lookup(self, message_id: str) -> PublicationReceipt | None:
        """The retained acceptance, or None. None does not prove it never happened."""
        if "idempotent_publish" not in self._requirement.features:
            raise MessagingError("unsupported")
        return await self._owner.lookup(self._requirement, message_id)

    async def stage(self, message: OutgoingMessage, *, transaction: object) -> None:
        raise MessagingError("unsupported")

    def subscription(self, name: str) -> Subscription:
        if name not in self._requirement.subscriptions:
            raise MessagingError("denied")
        return Subscription(self._owner, self._requirement, name)


class Subscription:
    def __init__(self, owner: Messaging, requirement: Requirement, name: str) -> None:
        self._owner, self._requirement, self.name = owner, requirement, name

    def _label(self) -> str:
        return f"{self._requirement.resource}:{self.name}"

    async def receive(
        self, *, limit: int, wait_ms: int, visibility_ms: int
    ) -> tuple[Delivery, ...]:
        """At most `limit` deliveries, each leased for `visibility_ms`. Settle every one.

        An empty result means nothing was seen before the wait ended, not that the
        subscription is drained.
        """
        bounds = self._owner.limits
        count = _bounded(limit, 1, bounds.max_batch)
        wait = _bounded(wait_ms, 0, bounds.max_wait_ms)
        lease = _bounded(visibility_ms, 1, bounds.max_visibility_ms)
        return await self._owner.call(
            self._requirement,
            "receive",
            self._label(),
            lambda: self._owner.store.receive(
                self._requirement, self.name, count, wait, lease, bounds
            ),
            True,
        )

    async def ack(self, receipt: str) -> SettlementReceipt:
        return await self._settle("ack", receipt, "", 0)

    async def retry(
        self, receipt: str, *, delay_ms: int, reason: str
    ) -> SettlementReceipt:
        bounds = self._owner.limits
        delay = _bounded(delay_ms, 0, bounds.max_retry_delay_ms)
        if delay > 0 and "delayed_retry" not in self._requirement.features:
            raise MessagingError("unsupported")
        return await self._settle("retry", receipt, self._owner.reason(reason), delay)

    async def reject(self, receipt: str, *, reason: str) -> SettlementReceipt:
        return await self._settle("reject", receipt, self._owner.reason(reason), 0)

    async def _settle(
        self, method: str, receipt: str, reason: str, delay: int
    ) -> SettlementReceipt:
        if not isinstance(receipt, str) or not receipt:
            raise MessagingError("invalid_request")
        return await self._owner.call(
            self._requirement,
            method,
            self._label(),
            lambda: self._owner.store.settle(
                self._requirement,
                self.name,
                receipt,
                method,
                reason,
                delay,
                self._owner.limits,
            ),
            True,
        )

    async def extend(self, receipt: str, *, visibility_ms: int) -> LeaseReceipt:
        if "extend_visibility" not in self._requirement.features:
            raise MessagingError("unsupported")
        if not isinstance(receipt, str) or not receipt:
            raise MessagingError("invalid_request")
        bounds = self._owner.limits
        lease = _bounded(visibility_ms, 1, bounds.max_visibility_ms)
        return await self._owner.call(
            self._requirement,
            "extend",
            self._label(),
            lambda: self._owner.store.extend(
                self._requirement, self.name, receipt, lease, bounds
            ),
            True,
        )


class MessagingContext(Protocol):
    def messaging(self) -> Messaging: ...


def for_resource(context: MessagingContext, resource: str) -> Channel:
    return context.messaging().channel(resource)


def payloads(context: MessagingContext) -> Payloads:
    return context.messaging().payloads()


def create_messaging(
    requirements: Sequence[Requirement],
    store: Store,
    codecs: Mapping[str, PayloadCodec],
    limits: Limits,
    reason_codes: frozenset[str],
    actor: Actor,
    authority: Authority | None = None,
) -> Messaging:
    return Messaging(
        requirements, store, codecs, limits, reason_codes, actor, authority
    )
