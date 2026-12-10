"""Declared channels, messages, receipts and the error type (CONTRACT-022)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
KINDS = frozenset({"email", "chat"})


class NotifyError(Exception):
    """A refusal with a stable code: `unknown_channel`, `recipient_refused`,
    `backpressure`, `unavailable`, `invalid_request`, `permission_denied` or
    `capability_unavailable`. It never carries an address or a body."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class ChannelSpec:
    id: str
    kind: str
    templates: tuple[str, ...] = ()


@dataclass(frozen=True)
class Message:
    """What a backend delivers: a resolved address and rendered text, no raw headers."""

    channel: str
    kind: str
    address: str
    subject: str
    body: str
    idempotency: str = ""


@dataclass(frozen=True)
class Receipt:
    channel: str
    recipient: str
    key: str
    status: str
    provider_id: str
    accepted_at: datetime


def _items(value: object) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise NotifyError("invalid_request", "channels")
    return value


def _name(value: object) -> str:
    if not isinstance(value, str) or NAME.fullmatch(value) is None:
        raise NotifyError("invalid_request", "name")
    return value


def _channel(item: object) -> ChannelSpec:
    if not isinstance(item, Mapping) or not {"id", "kind"} <= item.keys():
        raise NotifyError("invalid_request", "channel")
    if not set(item) <= {"id", "kind", "templates"} or item["kind"] not in KINDS:
        raise NotifyError("invalid_request", "channel")
    templates = tuple(_name(t) for t in _items(item.get("templates", ())))
    if len(set(templates)) != len(templates):
        raise NotifyError("invalid_request", "templates")
    return ChannelSpec(_name(item["id"]), str(item["kind"]), templates)


def parse_channels(settings: object) -> tuple[ChannelSpec, ...]:
    """Validate `settings.channels` against `notifications.schema.json`."""
    found = tuple(_channel(item) for item in _items(settings))
    if len({c.id for c in found}) != len(found):
        raise NotifyError("invalid_request", "channels")
    return found


_ADDRESS_FORBIDDEN = frozenset(" \t\r\n,;<>\"'()[]\\")


def valid_address(address: str) -> bool:
    """One mailbox only: a single `@`, no whitespace, comma, semicolon, bracket, quote or
    control character, at most 254 characters. A comma or newline cannot reach a second
    recipient."""
    if not 3 <= len(address) <= 254 or address.count("@") != 1:
        return False
    local, _, domain = address.partition("@")
    if not local or not domain or domain.startswith(".") or domain.endswith("."):
        return False
    return not any(
        c in _ADDRESS_FORBIDDEN or not c.isprintable() or ord(c) < 33 for c in address
    )


def idempotency_digest(channel: str, key: str) -> str:
    """Hex SHA-256 of channel and key: what a provider may see, never the raw key."""
    return hashlib.sha256(f"{channel}\0{key}".encode()).hexdigest()
