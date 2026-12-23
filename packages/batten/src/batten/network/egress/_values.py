"""Connection declarations and values for `batten.network.egress/1` (CONTRACT-029)."""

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


PUBLIC_RATE_MAX = 600


@dataclass(frozen=True)
class ConnectionSpec:
    """`host` is None for the public-fetch connection, which names its host per fetch and
    carries `public_per_minute` instead."""

    id: str
    host: str | None
    methods: frozenset[str]
    secret_purpose: str | None = None
    timeout_ms: int | None = None
    response_bytes: int | None = None
    person_audience: str | None = None
    public_per_minute: int | None = None

    @property
    def public(self) -> bool:
        return self.host is None


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


def parse_connections(settings: object) -> tuple[ConnectionSpec, ...]:
    """Validate `settings.connections` against the schema in CONTRACT-029."""
    if not isinstance(settings, Sequence) or isinstance(settings, (str, bytes)):
        raise EgressError("invalid_requirement")
    found = tuple(_spec(item) for item in settings)
    if len({spec.id for spec in found}) != len(found):
        raise EgressError("invalid_requirement")
    if sum(1 for spec in found if spec.public) > 1:
        raise EgressError("invalid_requirement")
    return found


def _spec(item: object) -> ConnectionSpec:
    allowed = {"id", "host", "public", "methods", "auth", "limits"}
    if not isinstance(item, Mapping) or not {"id", "methods"} <= item.keys():
        raise EgressError("invalid_requirement")
    if not set(item) <= allowed or ("host" in item) == ("public" in item):
        raise EgressError("invalid_requirement")
    if "public" in item:
        return _public(item)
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
    kind, name = _auth(item.get("auth"))
    return ConnectionSpec(
        str(ident),
        str(host),
        frozenset(str(method) for method in methods),
        name if kind == "secret" else None,
        timeout,
        size,
        name if kind == "person" else None,
    )


def _public(item: Mapping[object, object]) -> ConnectionSpec:
    """The public-fetch connection: GET only, no credential, and a rate per minute."""
    ident, public, methods = item["id"], item["public"], item["methods"]
    rate = public.get("per_minute") if isinstance(public, Mapping) else None
    if not isinstance(rate, int) or isinstance(rate, bool):
        raise EgressError("invalid_requirement")
    valid = (
        isinstance(ident, str)
        and SLUG.fullmatch(ident) is not None
        and isinstance(public, Mapping)
        and set(public) == {"per_minute"}
        and 1 <= rate <= PUBLIC_RATE_MAX
        and isinstance(methods, Sequence)
        and not isinstance(methods, (str, bytes))
        and list(methods) == ["GET"]
        and "auth" not in item
    )
    if not valid:
        raise EgressError("invalid_requirement")
    timeout, size = _limits(item.get("limits"))
    return ConnectionSpec(
        str(ident),
        None,
        frozenset({"GET"}),
        timeout_ms=timeout,
        response_bytes=size,
        public_per_minute=rate,
    )


AUTH = {"secret": "purpose", "person": "audience"}


def _auth(auth: object) -> tuple[str | None, str | None]:
    """Which credential the host adds, and its name: a secret's purpose or the audience of
    the signed-in person's token."""
    if auth is None:
        return None, None
    if not isinstance(auth, Mapping) or len(auth) != 1:
        raise EgressError("invalid_requirement")
    ((kind, value),) = auth.items()
    field = AUTH.get(kind) if isinstance(kind, str) else None
    if field is None or not isinstance(value, Mapping) or set(value) != {field}:
        raise EgressError("invalid_requirement")
    name = value[field]
    if not isinstance(name, str) or SLUG.fullmatch(name) is None:
        raise EgressError("invalid_requirement")
    return kind, name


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
