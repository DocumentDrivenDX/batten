"""Declared channels, messages, receipts and the error type (CONTRACT-022)."""

from __future__ import annotations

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
