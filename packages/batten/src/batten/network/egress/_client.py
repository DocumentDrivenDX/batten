"""Enforcement of the egress rules; the transport only moves bytes (CONTRACT-029)."""

from __future__ import annotations

import asyncio
import json as jsonlib
import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlencode, urlsplit

from batten.contracts import outgoing_traceparent
from batten.secrets import Secrets, SecretsError

from ._values import (
    FORBIDDEN_HEADERS,
    METHODS,
    ConnectionSpec,
    EgressError,
    Response,
)

PATH = re.compile(r"^/(?!/)[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")
TOKEN = re.compile(r"[\x21-\x7e]+")
HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")


@dataclass(frozen=True)
class RawResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    truncated: bool = False


class Transport(Protocol):
    """Sends one request over TLS to `host` port 443 and never follows redirects."""

    async def send(
        self,
        *,
        host: str,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_ms: int,
        max_bytes: int,
    ) -> RawResponse: ...


class Authority(Protocol):
    async def observe(
        self, connection: str, method: str, status: int | str, duration_ms: int
    ) -> None: ...


Permit = Callable[[str, str | None, str | None], Awaitable[bool]]
"""Asked before each request with the host, the secret purpose (or None) and the audience of
the person's token (or None): is the approval still live?"""

PersonToken = Callable[[str, str], Awaitable[str | None]]
"""Asked with the audience and the host for the signed-in person's token; None when there is
nobody signed in or no token for that audience."""


@dataclass(frozen=True)
class Caps:
    """Host binding: ceilings the declaration may lower, and the operator's approvals.

    A declaration only requests a host. Nothing is reachable until `approved_hosts` names it
    (the default is none), and a secret is sent only to hosts `secret_hosts` pairs with its
    purpose, so a declaration cannot aim a bound secret at a host of its own choosing. In the
    same way `person_hosts` names the hosts that may receive a person's token for an audience."""

    timeout_ms: int = 10_000
    response_bytes: int = 1_048_576
    approved_hosts: frozenset[str] = frozenset()
    secret_hosts: Mapping[str, frozenset[str]] = field(default_factory=dict)
    person_hosts: Mapping[str, frozenset[str]] = field(default_factory=dict)


class Connection:
    def __init__(
        self,
        spec: ConnectionSpec,
        transport: Transport,
        caps: Caps,
        secrets: Secrets | None,
        authority: Authority | None,
        gate: Callable[[], bool] | None = None,
        permit: Permit | None = None,
        person: PersonToken | None = None,
    ) -> None:
        self._person = person
        self._gate = gate
        self._permit = permit
        self._spec = spec
        self._transport = transport
        self._secrets = secrets
        self._authority = authority
        self._timeout = min(spec.timeout_ms or caps.timeout_ms, caps.timeout_ms)
        self._bytes = min(
            spec.response_bytes or caps.response_bytes, caps.response_bytes
        )

    async def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        json: object = None,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        name = self._spec.id
        started = time.monotonic()
        try:
            target, body, sent = await self._prepare(method, path, query, json, headers)
        except EgressError as error:
            with suppress(Exception):
                await self._observe(method, error.code, started)
            raise
        started = time.monotonic()
        start_failed = False
        try:
            await self._observe(method, "started", started)
        except Exception:
            start_failed = True
        except BaseException:
            del sent
            raise
        if start_failed:
            del sent
            raise EgressError("audit_unavailable", name)
        sending = self._send(method, target, sent, body, started)
        del sent
        return await sending

    async def _prepare(
        self,
        method: str,
        path: str,
        query: Mapping[str, str] | None,
        json: object,
        headers: Mapping[str, str] | None,
    ) -> tuple[str, bytes | None, dict[str, str]]:
        name = self._spec.id
        if self._gate is not None and not self._gate():
            raise EgressError("permission_denied", name)
        if self._permit is not None and not await self._permit(
            self._spec.host, self._spec.secret_purpose, self._spec.person_audience
        ):
            raise EgressError("permission_denied", name)
        if method not in self._spec.methods:
            raise EgressError("method_not_allowed", name)
        target = _target(path, query, name)
        body = None if json is None else jsonlib.dumps(json).encode()
        sent = await self._headers(headers, body is not None)
        return target, body, sent

    async def _send(
        self,
        method: str,
        target: str,
        sent: dict[str, str],
        body: bytes | None,
        started: float,
    ) -> Response:
        outcome: int | str = "egress_failed"
        dispatched = False
        keep = False
        pending = [sent]
        del sent
        try:
            if self._spec.person_audience is not None:
                # Recorded first: getting the token may itself call another service.
                token = await self._person_token(self._spec.person_audience, started)
                pending[0] = {**pending[0], "Authorization": f"Bearer {token}"}
                del token
            timeout_ms = self._remaining(started)
            dispatched = True
            call = self._transport.send(
                host=self._spec.host,
                method=method,
                target=target,
                headers=pending[0],
                body=body,
                timeout_ms=timeout_ms,
                max_bytes=self._bytes,
            )
            pending.clear()
            raw = await call
            outcome = self._check(raw)
            return Response(raw.status, dict(raw.headers), raw.body)
        except EgressError as error:
            outcome, keep = error.code, not dispatched
            raise
        except asyncio.CancelledError:
            outcome, keep = "cancelled", True
            raise
        finally:
            pending.clear()
            audit_failed = False
            try:
                await self._observe(method, outcome, started)
            except Exception:
                audit_failed = True
            if audit_failed and not keep:
                lost = "audit_unavailable" if method == "GET" else "uncertain"
                raise EgressError(lost, self._spec.id) from None

    def _check(self, raw: RawResponse) -> int | str:
        if raw.truncated or len(raw.body) > self._bytes:
            raise EgressError("egress_limit", self._spec.id)
        if 300 <= raw.status < 400:
            locations = [v for k, v in raw.headers.items() if k.lower() == "location"]
            if len(locations) > 1 or any(not self._same_host(loc) for loc in locations):
                raise EgressError("egress_refused", self._spec.id)
        return raw.status

    def _same_host(self, location: str) -> bool:
        location = location.strip(" \t")
        if not location or _has_unsafe_location_chars(location):
            return False
        try:
            parts = urlsplit(location)
        except ValueError:
            return False
        if not parts.scheme and not parts.netloc:
            if location.startswith("//"):
                return False
            return ":" not in parts.path.split("/", 1)[0]
        if parts.scheme != "https":
            return False
        host, sep, port = parts.netloc.partition(":")
        return host.lower() == self._spec.host and (
            not sep or port.lstrip("0") == "443"
        )

    async def _headers(
        self, extra: Mapping[str, str] | None, has_body: bool
    ) -> dict[str, str]:
        sent = {"Accept": "*/*"}
        for key, value in (extra or {}).items():
            if (
                HEADER_NAME.fullmatch(key) is None
                or key.lower() in FORBIDDEN_HEADERS
                or "\r" in value
                or "\n" in value
            ):
                raise EgressError("invalid_request", self._spec.id)
            sent[key] = value
        if has_body:
            sent.setdefault("Content-Type", "application/json")
        trace = outgoing_traceparent()
        if trace is not None and "traceparent" not in {key.lower() for key in sent}:
            sent["traceparent"] = trace
        purpose = self._spec.secret_purpose
        if purpose is not None:
            sent["Authorization"] = "Bearer " + await self._credential(purpose)
        return sent

    def _remaining(self, started: float) -> int:
        """The milliseconds left to send in. Getting a person's token counts against the
        connection's one deadline, and once that has passed nothing more is attempted."""
        if self._spec.person_audience is None:
            return self._timeout
        left = self._timeout - math.ceil((time.monotonic() - started) * 1000)
        if left <= 0:
            raise EgressError("egress_limit", self._spec.id)
        return left

    async def _person_token(self, audience: str, started: float) -> str:
        """The person's token for this host, or a refusal. Never a secret, never the
        application's own credential."""
        token, left = None, self._remaining(started)
        if self._person is not None:
            try:
                async with asyncio.timeout(left / 1000):
                    token = await self._person(audience, self._spec.host)
            except TimeoutError:
                raise EgressError("egress_limit", self._spec.id) from None
            except Exception:
                raise EgressError("egress_failed", self._spec.id) from None
        if token is None:
            raise EgressError("permission_denied", self._spec.id)
        if not TOKEN.fullmatch(token):
            del token
            raise EgressError("egress_failed", self._spec.id)
        return token

    async def _credential(self, purpose: str) -> str:
        if self._secrets is None:
            raise EgressError("egress_failed", self._spec.id)
        try:
            secret = await self._secrets.resolve(purpose)
        except SecretsError:
            raise EgressError("egress_failed", self._spec.id) from None
        token = secret.reveal()
        if not TOKEN.fullmatch(token):
            del token, secret
            raise EgressError("egress_failed", self._spec.id)
        return token

    async def _observe(self, method: str, outcome: int | str, started: float) -> None:
        if self._authority is not None:
            elapsed = int((time.monotonic() - started) * 1000)
            await self._authority.observe(
                self._spec.id, _audit_method(method), outcome, elapsed
            )


def _audit_method(method: str) -> str:
    return method if isinstance(method, str) and method in METHODS else "-"


def _has_unsafe_location_chars(location: str) -> bool:
    return "\\" in location or any(
        ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in location
    )


def _target(path: str, query: Mapping[str, str] | None, name: str) -> str:
    if PATH.fullmatch(path) is None:
        raise EgressError("invalid_request", name)
    if not query:
        return path
    return path + "?" + urlencode(query)


class Egress:
    def __init__(self, connections: Mapping[str, Connection]) -> None:
        self._connections = connections

    def connection(self, ident: str) -> Connection:
        found = self._connections.get(ident)
        if found is None:
            raise EgressError("unknown_connection", ident)
        return found


class EgressContext(Protocol):
    def egress(self) -> Egress: ...


def connection(context: EgressContext, ident: str) -> Connection:
    return context.egress().connection(ident)


def create_egress(
    specs: Sequence[ConnectionSpec],
    transport: Transport,
    caps: Caps | None = None,
    secrets: Secrets | None = None,
    authority: Authority | None = None,
    gate: Callable[[], bool] | None = None,
    permit: Permit | None = None,
    person: PersonToken | None = None,
) -> Egress:
    """Admit the declarations: refuse unapproved hosts, a secret or a person's token not
    approved for its host, and a missing source for either."""
    caps = caps or Caps()
    for spec in specs:
        if spec.host not in caps.approved_hosts:
            raise EgressError("capability_unavailable", spec.id)
        purpose = spec.secret_purpose
        if purpose is not None and spec.host not in caps.secret_hosts.get(purpose, ()):
            raise EgressError("capability_unavailable", spec.id)
        if spec.secret_purpose is not None and secrets is None:
            raise EgressError("capability_unavailable", spec.id)
        audience = spec.person_audience
        if audience is not None and (
            person is None or spec.host not in caps.person_hosts.get(audience, ())
        ):
            raise EgressError("capability_unavailable", spec.id)
    return Egress({
        spec.id: Connection(
            spec, transport, caps, secrets, authority, gate, permit, person
        )
        for spec in specs
    })
