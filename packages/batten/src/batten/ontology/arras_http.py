"""`batten.ontology.Backend` over the operator surface of an Arras host (HTTP).

Arras is a library that a host embeds; its operator surface (`POST /query`,
`POST /actions/{module}/{action}/invoke`) is mounted and authenticated by that host. This
client calls such a host through the egress `Transport` (TLS, port 443, no redirects).

Every call runs as the calling person: `Credentials.credential(actor)` supplies that person's
token, and a person without one is refused before any request. Nothing falls back to a service
identity. When the host sits behind workspace sign-in, a `GatewayToken` is sent as
`Authorization: Bearer` and the person's token travels in a second header named by the
binding (`credential_header`).

The client holds no cache and no state of its own. A read is retried once on 429, 503 or a
connect failure; an invocation is never retried, and needs a caller-held idempotency key by
default because a timeout after the request is sent leaves its effect unknown."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import quote

from batten.contracts import Actor
from batten.network.egress import EgressError, RawResponse, Transport
from batten.ontology import OntologyError, Receipt, Rows

HOST = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
PATH = re.compile(r"^/[A-Za-z0-9._~-]+(/[A-Za-z0-9._~-]+)*$|^/$")
HEADER = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")
SLUG = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
SCHEME = re.compile(r"^[A-Za-z]{0,32}$")
FORBIDDEN = frozenset({
    "host",
    "cookie",
    "proxy-authorization",
    "content-length",
    "content-type",
    "transfer-encoding",
    "connection",
})
KEYS = frozenset({
    "host",
    "base_path",
    "timeout_ms",
    "read_retries",
    "max_in_flight",
    "credential_header",
    "credential_scheme",
    "require_invoke_key",
    "max_rows",
    "gateway_secret",
    "actions",
})
MAX_STATEMENT = 4000
MAX_BODY = 256 * 1024
MAX_REPLY = 1_048_576
MAX_TIMEOUT_MS = 30_000
MAX_ROWS = 100
MAX_RETRY_AFTER = 2.0
STATUS = {
    400: "invalid_request",
    413: "invalid_request",
    501: "invalid_request",
    401: "permission_denied",
    403: "permission_denied",
    404: "permission_denied",
    422: "precondition_failed",
}


class Credentials(Protocol):
    """The person's own credential for the Arras host, or None. Same shape as
    `batten.governed.Credentials`, so one object can serve both."""

    async def credential(self, actor: Actor) -> str | None: ...


class GatewayToken(Protocol):
    """The transport credential for a host behind workspace sign-in: it proves the app may
    reach the Arras host, not who the person is."""

    async def token(self) -> str | None: ...


@dataclass(frozen=True)
class ArrasEndpoint:
    host: str
    base_path: str = "/api/operate"
    timeout_ms: int = 10_000
    read_retries: int = 1
    max_in_flight: int = 8
    credential_header: str = "authorization"
    credential_scheme: str = "Bearer"
    require_invoke_key: bool = True
    max_rows: int = MAX_ROWS
    gateway_secret: str | None = None
    actions: Mapping[str, tuple[str, str]] = field(default_factory=dict)


def _bad() -> OntologyError:
    return OntologyError("invalid_requirement")


def _int(settings: Mapping[str, object], key: str, default: int, high: int) -> int:
    value = settings.get(key, default)
    if type(value) is not int or not 0 <= value <= high:
        raise _bad()
    return value


def _actions(value: object) -> dict[str, tuple[str, str]]:
    if not isinstance(value, Mapping):
        raise _bad()
    found: dict[str, tuple[str, str]] = {}
    for slug, target in value.items():
        parts = target.split("/") if isinstance(target, str) else []
        if (
            not isinstance(slug, str)
            or not SLUG.fullmatch(slug)
            or len(parts) != 2
            or not all(NAME.fullmatch(part) for part in parts)
        ):
            raise _bad()
        found[slug] = (parts[0], parts[1])
    return found


def parse_arras_binding(settings: Mapping[str, object]) -> ArrasEndpoint:
    """Validate an operator binding's `settings`; unknown keys, a wildcard or IP host, a port,
    a scheme or a path that is not plain fail closed with `invalid_requirement`."""
    if not isinstance(settings, Mapping) or not set(settings) <= KEYS:
        raise _bad()
    host, path = settings.get("host"), settings.get("base_path", "/api/operate")
    header = settings.get("credential_header", "authorization")
    scheme = settings.get("credential_scheme", "Bearer")
    secret, invoke_key = (
        settings.get("gateway_secret"),
        settings.get("require_invoke_key", True),
    )
    if (
        not isinstance(host, str)
        or not HOST.fullmatch(host)
        or not isinstance(path, str)
        or not PATH.fullmatch(path)
        or ".." in path
        or not isinstance(header, str)
        or not HEADER.fullmatch(header)
        or header in FORBIDDEN
        or not isinstance(scheme, str)
        or not SCHEME.fullmatch(scheme)
        or (secret is not None and (not isinstance(secret, str) or not secret))
        or type(invoke_key) is not bool
        or (secret is not None and header == "authorization")
    ):
        raise _bad()
    timeout = _int(settings, "timeout_ms", 10_000, MAX_TIMEOUT_MS)
    in_flight = _int(settings, "max_in_flight", 8, 64)
    rows = _int(settings, "max_rows", MAX_ROWS, MAX_ROWS)
    if timeout < 1 or in_flight < 1 or rows < 1:
        raise _bad()
    return ArrasEndpoint(
        host,
        path.rstrip("/") if path != "/" else "",
        timeout,
        _int(settings, "read_retries", 1, 3),
        in_flight,
        header,
        scheme,
        invoke_key,
        rows,
        secret,
        _actions(settings.get("actions", {})),
    )


def _unavailable(item: str) -> OntologyError:
    return OntologyError("unavailable", item)


def _error_type(raw: RawResponse) -> str | None:
    try:
        value = json.loads(raw.body)
    except ValueError:
        return None
    error = value.get("error") if isinstance(value, dict) else None
    kind = error.get("type") if isinstance(error, dict) else None
    return kind if isinstance(kind, str) else None


def _refusal(raw: RawResponse, item: str) -> OntologyError:
    """Map a non-success answer by status and `error.type` only: never message or detail."""
    if raw.status == 409:
        kind = _error_type(raw)
        return OntologyError(
            "unavailable" if kind == "NotYetCurrent" else "precondition_failed", item
        )
    return OntologyError(STATUS.get(raw.status, "unavailable"), item)


def _retry_after(raw: RawResponse) -> float:
    for name, value in raw.headers.items():
        if name.lower() == "retry-after" and value.strip().isdigit():
            return min(float(value), MAX_RETRY_AFTER)
    return 0.0


def _object(raw: RawResponse, item: str) -> Mapping[str, object]:
    try:
        value = json.loads(raw.body)
    except ValueError:
        raise _unavailable(item) from None
    if raw.truncated or not isinstance(value, dict):
        raise _unavailable(item)
    return value


def _count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


class ArrasHttpBackend:
    """Reads and invokes through an Arras host as the calling person."""

    def __init__(
        self,
        endpoint: ArrasEndpoint,
        credentials: Credentials,
        transport: Transport,
        *,
        gateway: GatewayToken | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if (gateway is not None) == (endpoint.gateway_secret is None):
            raise ValueError("a gateway token and `gateway_secret` go together")
        if gateway is not None and endpoint.credential_header == "authorization":
            raise ValueError("the person's token needs its own header behind a gateway")
        self._endpoint, self._credentials, self._transport = (
            endpoint,
            credentials,
            transport,
        )
        self._gateway, self._sleep = gateway, sleep
        self._slots = asyncio.Semaphore(endpoint.max_in_flight)

    def __repr__(self) -> str:
        return "ArrasHttpBackend()"

    async def _headers(self, actor: Actor, item: str) -> dict[str, str]:
        credential = await self._credentials.credential(actor)
        if not credential or not credential.isprintable() or "\n" in credential:
            raise OntologyError("permission_denied", item)
        endpoint = self._endpoint
        value = f"{endpoint.credential_scheme} {credential}".strip()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            endpoint.credential_header: value,
        }
        if self._gateway is not None:
            gateway = await self._gateway.token()
            if not gateway:
                raise _unavailable(item)
            headers["Authorization"] = f"Bearer {gateway}"
        return headers

    async def _post(
        self, actor: Actor, target: str, body: object, item: str, retries: int
    ) -> Mapping[str, object]:
        try:
            data = json.dumps(body).encode()
        except (TypeError, ValueError):
            raise OntologyError("invalid_request", item) from None
        if len(data) > MAX_BODY:
            raise OntologyError("invalid_request", item)
        headers = await self._headers(actor, item)
        for attempt in range(retries + 1):
            last = attempt == retries
            try:
                async with self._slots:
                    raw = await self._transport.send(
                        host=self._endpoint.host,
                        method="POST",
                        target=self._endpoint.base_path + target,
                        headers=headers,
                        body=data,
                        timeout_ms=self._endpoint.timeout_ms,
                        max_bytes=MAX_REPLY,
                    )
            except EgressError:
                if last:
                    raise _unavailable(item) from None
                continue
            if 200 <= raw.status < 300:
                return _object(raw, item)
            if raw.status in (429, 503) and not last:
                await self._sleep(_retry_after(raw))
                continue
            raise _refusal(raw, item)
        raise _unavailable(item)

    async def read(
        self,
        actor: Actor,
        module: str,
        statement: str,
        params: Mapping[str, object],
        *,
        limit: int,
        consistency: str,
    ) -> Rows:
        if len(statement) > MAX_STATEMENT:
            raise OntologyError("invalid_request", module)
        sent = min(limit, self._endpoint.max_rows)
        body = {
            "module": module,
            "sql": statement,
            "params": dict(params),
            "consistency": consistency,
            "limit": sent,
        }
        data = await self._post(
            actor, "/query", body, module, self._endpoint.read_retries
        )
        columns, rows, freshness = (
            data.get("columns"),
            data.get("rows"),
            data.get("freshness"),
        )
        if not (
            isinstance(columns, list)
            and isinstance(rows, list)
            and isinstance(freshness, dict)
        ):
            raise _unavailable(module)
        names = tuple(c.get("name") for c in columns if isinstance(c, dict))
        stated = tuple(freshness.get(k) for k in ("backend", "asOf", "consistency"))
        if (
            len(names) != len(columns)
            or not all(isinstance(n, str) for n in names)
            or not all(isinstance(r, dict) for r in rows)
            or not all(isinstance(s, str) and s for s in stated)
        ):
            raise _unavailable(module)
        rows = rows[:sent]
        cut = data.get("truncated") is True or (sent < limit and len(rows) >= sent)
        return Rows(
            tuple(str(n) for n in names),
            tuple(dict(r) for r in rows),
            cut,
            str(stated[0]),
            str(stated[1]),
            str(stated[2]),
        )

    async def invoke(
        self,
        actor: Actor,
        action: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
    ) -> Receipt:
        target = self._endpoint.actions.get(action)
        if target is None:
            raise OntologyError("unknown_ontology_item", action)
        if key is None and self._endpoint.require_invoke_key:
            raise OntologyError("invalid_request", action)
        module, name = target
        path = f"/actions/{quote(module, safe='')}/{quote(name, safe='')}/invoke"
        body = {"inputs": dict(inputs), "idempotency_key": key}
        data = await self._post(actor, path, body, action, 0)
        extra = {"group": data["group"]} if isinstance(data.get("group"), str) else {}
        return Receipt(
            action,
            _count(data.get("created")),
            _count(data.get("updated")),
            _count(data.get("deleted")),
            _count(data.get("linked")),
            _count(data.get("unlinked")),
            str(data.get("token", "")),
            data.get("replayed") is True,
            extra,
        )


__all__ = [
    "ArrasEndpoint",
    "ArrasHttpBackend",
    "Credentials",
    "GatewayToken",
    "parse_arras_binding",
]
