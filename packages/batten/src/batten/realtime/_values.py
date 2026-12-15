"""Declared channels, messages and the error type (CONTRACT-023)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
SCOPES = frozenset({"application", "user"})
MAX_PAYLOAD_BYTES = 16384


class RealtimeError(Exception):
    """A refusal with a stable code: `unknown_channel`, `invalid_value`, `backpressure`,
    `invalid_request`, `permission_denied`, `capability_unavailable`, `audit_unavailable`
    (not published) or `uncertain` (perhaps published, not recorded)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Limits:
    """At most `publishes` per channel in any `window_seconds`; queues hold `queue` messages;
    one person holds at most `subscribers_per_subject` streams and the process at most
    `subscriptions`."""

    publishes: int = 600
    window_seconds: float = 60.0
    queue: int = 64
    subscribers_per_subject: int = 8
    subscriptions: int = 1000


@dataclass(frozen=True)
class ChannelSpec:
    id: str
    payload: str
    scope: str = "application"


@dataclass(frozen=True)
class Message:
    channel: str
    value: object
    at: datetime


def _name(value: object) -> str:
    if not isinstance(value, str) or NAME.fullmatch(value) is None:
        raise RealtimeError("invalid_request", "name")
    return value


def _channel(item: object) -> ChannelSpec:
    if not isinstance(item, Mapping) or not {"id", "payload"} <= item.keys():
        raise RealtimeError("invalid_request", "channel")
    scope = item.get("scope", "application")
    if not set(item) <= {"id", "payload", "scope"} or scope not in SCOPES:
        raise RealtimeError("invalid_request", "channel")
    return ChannelSpec(_name(item["id"]), _name(item["payload"]), str(scope))


def parse_channels(settings: object) -> tuple[ChannelSpec, ...]:
    """Validate `settings.channels` against `realtime.schema.json`."""
    if not isinstance(settings, Sequence) or isinstance(settings, (str, bytes)):
        raise RealtimeError("invalid_request", "channels")
    found = tuple(_channel(item) for item in settings)
    if len({c.id for c in found}) != len(found):
        raise RealtimeError("invalid_request", "channels")
    return found


def json_value(value: object) -> bool:
    """The default payload check: JSON, no NaN, at most 16 KiB."""
    try:
        return len(json.dumps(value, allow_nan=False).encode()) <= MAX_PAYLOAD_BYTES
    except (TypeError, ValueError):
        return False
