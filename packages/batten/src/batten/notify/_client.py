"""Client for `batten.notify/1` (CONTRACT-022): declared channels, typed values, audited."""

from __future__ import annotations

import asyncio
import re
import string
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar

from batten.contracts import Actor, recorded

from ._values import (
    ChannelSpec,
    Message,
    NotifyError,
    Receipt,
    idempotency_digest,
    valid_address,
)

KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
MAX_VALUES = 32
MAX_VALUE_CHARS = 1024
T = TypeVar("T")


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


class Directory(Protocol):
    async def address(self, recipient: str, kind: str) -> str | None: ...


class Backend(Protocol):
    async def deliver(self, message: Message) -> str: ...


@dataclass(frozen=True)
class Template:
    subject: str
    body: str


@dataclass(frozen=True)
class Limits:
    sends: int = 100
    window_seconds: float = 60.0
    per_recipient: int | None = None
    daily: int | None = None

    def __post_init__(self) -> None:
        counts = (self.sends, self.per_recipient, self.daily)
        if any(c is not None and (type(c) is not int or c < 1) for c in counts):
            raise ValueError("limits must be positive integers")
        if not self.window_seconds > 0:
            raise ValueError("limits window_seconds must be positive")


@dataclass(frozen=True)
class Reservation:
    channel: str
    key: str
    recipient: str
    token: str


class SendLedger(Protocol):
    async def claim(
        self,
        channel: str,
        key: str,
        recipient: str,
        template: str,
        limits: Limits,
        lease_seconds: float,
    ) -> Receipt | Reservation: ...

    async def commit(self, reservation: Reservation, provider_id: str) -> Receipt: ...

    async def release(self, reservation: Reservation) -> None: ...


@dataclass(frozen=True)
class ChannelBinding:
    backend: Backend
    templates: Mapping[str, Template]
    limits: Limits = Limits()
    recipients: frozenset[str] | None = None
    lease_seconds: float = 120.0

    def __post_init__(self) -> None:
        if not self.lease_seconds > 0:
            raise ValueError("lease_seconds must be positive")


def _text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if not isinstance(value, (str, int, float)):
        raise NotifyError("invalid_request", "values")
    text = str(value)
    if len(text) > MAX_VALUE_CHARS:
        raise NotifyError("invalid_request", "values")
    return text


def _render(template: Template, values: Mapping[str, object]) -> tuple[str, str]:
    if len(values) > MAX_VALUES:
        raise NotifyError("invalid_request", "values")
    typed = {str(k): _text(v) for k, v in values.items()}
    try:
        subject = string.Template(template.subject).substitute(typed)
        body = string.Template(template.body).substitute(typed)
    except (KeyError, ValueError):
        raise NotifyError("invalid_request", "values") from None
    if "\r" in subject or "\n" in subject:
        raise NotifyError("invalid_request", "values")
    return subject, body


class Channel:
    def __init__(self, owner: Notifications, spec: ChannelSpec) -> None:
        self._owner, self.spec = owner, spec

    async def send(
        self,
        recipient: str,
        template: str,
        values: Mapping[str, object],
        *,
        key: str,
    ) -> Receipt:
        return await self._owner.send(self.spec, recipient, template, values, key)


class Notifications:
    def __init__(
        self,
        specs: Sequence[ChannelSpec],
        bindings: Mapping[str, ChannelBinding],
        directory: Directory,
        ledger: SendLedger,
        actor: Actor,
        authority: Authority | None = None,
    ) -> None:
        self._specs = {spec.id: spec for spec in specs}
        self._bindings, self._directory, self._ledger = bindings, directory, ledger
        self._actor, self._authority = actor, authority

    def channel(self, id: str) -> Channel:
        spec = self._specs.get(id)
        if spec is None or id not in self._bindings:
            raise NotifyError("unknown_channel", id)
        return Channel(self, spec)

    async def send(
        self,
        spec: ChannelSpec,
        recipient: str,
        template: str,
        values: Mapping[str, object],
        key: str,
    ) -> Receipt:
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise NotifyError("invalid_request", "key")
        if not isinstance(recipient, str) or not recipient or len(recipient) > 256:
            raise NotifyError("invalid_request", "recipient")
        name = f"notify:send:{spec.id}:{recipient}"
        return await self._run(
            name, lambda: self._send(spec, recipient, template, values, key)
        )

    async def _send(
        self,
        spec: ChannelSpec,
        recipient: str,
        template: str,
        values: Mapping[str, object],
        key: str,
    ) -> Receipt:
        binding = self._bindings[spec.id]
        if template not in spec.templates or template not in binding.templates:
            raise NotifyError("unknown_channel", template)
        recipients = binding.recipients
        if recipients is not None and recipient not in recipients:
            raise NotifyError("recipient_refused", spec.id)
        subject, text = _render(binding.templates[template], values)
        address = await self._directory.address(recipient, spec.kind)
        if address is None or (spec.kind == "email" and not valid_address(address)):
            raise NotifyError("recipient_refused", spec.id)
        if not 0 < len(address) <= 254 or not address.isprintable():
            raise NotifyError("recipient_refused", spec.id)
        claimed = await self._ledger.claim(
            spec.id, key, recipient, template, binding.limits, binding.lease_seconds
        )
        if isinstance(claimed, Receipt):
            return claimed
        message = Message(
            spec.id, spec.kind, address, subject, text, idempotency_digest(spec.id, key)
        )
        try:
            provider_id = await binding.backend.deliver(message)
        except BaseException as error:
            await self._release(claimed)
            if isinstance(error, NotifyError):
                raise
            if isinstance(error, Exception):
                raise NotifyError("unavailable", spec.id) from None
            raise
        return await self._commit(claimed, provider_id)

    async def _release(self, reservation: Reservation) -> None:
        try:
            await asyncio.shield(self._ledger.release(reservation))
        except Exception:
            pass

    async def _commit(self, reservation: Reservation, provider_id: str) -> Receipt:
        for attempt in range(2):
            try:
                return await asyncio.shield(
                    self._ledger.commit(reservation, provider_id)
                )
            except NotifyError:
                raise
            except Exception:
                if attempt:
                    break
        raise NotifyError("unavailable", reservation.channel)

    async def _run(self, name: str, call: Callable[[], Awaitable[T]]) -> T:
        return await recorded(self._authority, name, True, call, NotifyError)


class NotifyContext(Protocol):
    def notify(self) -> Notifications: ...


def channel(context: NotifyContext, id: str) -> Channel:
    return context.notify().channel(id)


def create_notify(
    specs: Sequence[ChannelSpec],
    bindings: Mapping[str, ChannelBinding],
    directory: Directory,
    ledger: SendLedger,
    actor: Actor,
    authority: Authority | None = None,
) -> Notifications:
    return Notifications(specs, bindings, directory, ledger, actor, authority)
