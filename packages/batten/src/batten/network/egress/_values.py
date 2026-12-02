"""Connection declarations and values for `batten.network.egress/1` (CONTRACT-015)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
SLUG = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
HOST = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
FORBIDDEN_HEADERS = frozenset({
    "authorization",
    "cookie",
    "host",
    "proxy-authorization",
    "content-length",
    "transfer-encoding",
    "connection",
})


class EgressError(Exception):
    """A refusal with a code; it never carries a URL, header or body."""

    def __init__(self, code: str, connection: str | None = None) -> None:
        super().__init__(code if connection is None else f"{code}: {connection}")
        self.code = code
        self.connection = connection


@dataclass(frozen=True)
class ConnectionSpec:
    id: str
    host: str
    methods: frozenset[str]
    secret_purpose: str | None = None
    timeout_ms: int | None = None
    response_bytes: int | None = None


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


def parse_connections(settings: object) -> tuple[ConnectionSpec, ...]:
    """Validate `settings.connections` against the schema in CONTRACT-015."""
    if not isinstance(settings, Sequence) or isinstance(settings, (str, bytes)):
        raise EgressError("invalid_requirement")
    found = tuple(_spec(item) for item in settings)
    if len({spec.id for spec in found}) != len(found):
        raise EgressError("invalid_requirement")
    return found


def _spec(item: object) -> ConnectionSpec:
    allowed = {"id", "host", "methods", "auth", "limits"}
    if not isinstance(item, Mapping) or not {"id", "host", "methods"} <= item.keys():
        raise EgressError("invalid_requirement")
    if not set(item) <= allowed:
        raise EgressError("invalid_requirement")
    ident, host, methods = item["id"], item["host"], item["methods"]
    valid = (
        isinstance(ident, str)
        and SLUG.fullmatch(ident) is not None
        and isinstance(host, str)
        and HOST.fullmatch(host) is not None
        and isinstance(methods, Sequence)
        and not isinstance(methods, (str, bytes))
        and len(methods) > 0
        and len(set(methods)) == len(methods)
        and all(method in METHODS for method in methods)
    )
    if not valid:
        raise EgressError("invalid_requirement")
    timeout, size = _limits(item.get("limits"))
    return ConnectionSpec(
        str(ident),
        str(host),
        frozenset(str(method) for method in methods),
        _purpose(item.get("auth")),
        timeout,
        size,
    )


def _purpose(auth: object) -> str | None:
    if auth is None:
        return None
    secret = auth.get("secret") if isinstance(auth, Mapping) else None
    if not isinstance(auth, Mapping) or not isinstance(secret, Mapping):
        raise EgressError("invalid_requirement")
    purpose = secret.get("purpose")
    if (
        not isinstance(purpose, str)
        or SLUG.fullmatch(purpose) is None
        or set(auth) != {"secret"}
        or set(secret) != {"purpose"}
    ):
        raise EgressError("invalid_requirement")
    return purpose


def _limits(limits: object) -> tuple[int | None, int | None]:
    if limits is None:
        return None, None
    if not isinstance(limits, Mapping) or not set(limits) <= {
        "timeout_ms",
        "response_bytes",
    }:
        raise EgressError("invalid_requirement")
    values = [limits.get("timeout_ms"), limits.get("response_bytes")]
    for value in values:
        if value is not None and (
            not isinstance(value, int) or isinstance(value, bool) or value < 1
        ):
            raise EgressError("invalid_requirement")
    return values[0], values[1]
