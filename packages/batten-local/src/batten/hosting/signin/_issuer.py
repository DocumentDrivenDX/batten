from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import rsa

from ._keys import key_set
from ._token import SKEW_SECONDS, IdToken, Refused, check, parse
from ._transport import Answer, Transport, TransportError

KEYS_DEFAULT_SECONDS = 3600.0
KEYS_MIN_SECONDS = 300.0
KEYS_MAX_SECONDS = 24 * 3600.0
DISCOVERY_SECONDS = 24 * 3600.0
FETCH_INTERVAL_SECONDS = 300.0
BACKOFF_START_SECONDS = 1.0
REFRESH_FRACTION = 0.8
_MAX_AGE = re.compile(r"(?:^|,)\s*max-age\s*=\s*(\d{1,10})\s*(?:,|$)", re.IGNORECASE)


class _Invalid(Exception):
    pass


@dataclass(frozen=True)
class Endpoints:
    authorization: str
    token: str
    jwks: str
    end_session: str | None


def _https(url: object, *, root: bool = False) -> str:
    parts = urlsplit(url) if isinstance(url, str) else None
    if (
        parts is None
        or parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.fragment
        or (root and parts.query)
    ):
        raise _Invalid
    return str(url)


def _body(answer: Answer) -> dict[str, Any]:
    try:
        value = json.loads(answer.body.decode("utf-8"))
    except ValueError:
        raise _Invalid from None
    if answer.status != 200 or not isinstance(value, dict):
        raise _Invalid
    return value


def _lifetime(answer: Answer) -> float:
    found = _MAX_AGE.search(answer.headers.get("cache-control", ""))
    seconds = float(found.group(1)) if found else KEYS_DEFAULT_SECONDS
    return min(max(seconds, KEYS_MIN_SECONDS), KEYS_MAX_SECONDS)


class Issuer:
    def __init__(
        self,
        issuer: str,
        client_id: str,
        transport: Transport,
        clock: Callable[[], float] = time.time,
        *,
        skew: float = SKEW_SECONDS,
        fetch_interval: float = FETCH_INTERVAL_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        try:
            _https(issuer, root=True)
        except _Invalid:
            raise ValueError("the issuer must be an https URL") from None
        if not client_id:
            raise ValueError("the client id must not be empty")
        self.issuer, self.client_id = issuer, client_id
        self._transport, self._clock = transport, clock
        self._skew, self._interval, self._sleep = skew, fetch_interval, sleep
        self._due = 0.0
        self._backoff = BACKOFF_START_SECONDS / 2
        self._lock = asyncio.Lock()
        self._attempted: float | None = None
        self._endpoints: Endpoints | None = None
        self._endpoints_until = 0.0
        self._keys: dict[str, rsa.RSAPublicKey | None] = {}
        self._keys_until = 0.0
        self._fetched = False

    @property
    def ready(self) -> bool:
        return self._fetched

    @property
    def endpoints(self) -> Endpoints | None:
        return self._endpoints

    async def run(self) -> None:
        while True:
            await self._sleep(await self.tick())

    async def tick(self) -> float:
        async with self._lock:
            now = self._clock()
            if now >= self._due:
                await self._refresh(now)
            return max(self._due - self._clock(), 0.0)

    async def verify(self, token: str, nonce: str) -> IdToken:
        if not nonce:
            raise ValueError("a nonce is required")
        parsed = parse(token)
        key = await self._key(parsed.kid)
        return check(
            parsed,
            key,
            issuer=self.issuer,
            client_id=self.client_id,
            nonce=nonce,
            now=self._clock(),
            skew=self._skew,
        )

    async def _key(self, kid: str) -> rsa.RSAPublicKey:
        async with self._lock:
            now = self._clock()
            if now >= self._keys_until:
                raise Refused("keys_unavailable")
            if kid not in self._keys and self._may_fetch(now):
                await self._refresh(now)
            if kid not in self._keys or self._clock() >= self._keys_until:
                raise Refused("token_key")
            key = self._keys[kid]
            if key is None:
                raise Refused("token_signature")
            return key

    def _may_fetch(self, now: float) -> bool:
        return self._attempted is None or now - self._attempted >= self._interval

    async def _refresh(self, now: float) -> None:
        self._attempted = now
        try:
            if self._endpoints is None or now >= self._endpoints_until:
                self._endpoints = await self._discover()
                self._endpoints_until = now + DISCOVERY_SECONDS
            answer = await self._transport(self._endpoints.jwks)
            self._keys = key_set(_body(answer))
            lifetime = _lifetime(answer)
        except (TransportError, _Invalid, ValueError):
            self._backoff = min(self._backoff * 2, self._interval)
            self._due = now + self._backoff
            return
        self._keys_until = now + lifetime
        self._due = min(now + lifetime * REFRESH_FRACTION, self._endpoints_until)
        self._backoff = BACKOFF_START_SECONDS / 2
        self._fetched = True

    async def _discover(self) -> Endpoints:
        base = self.issuer.removesuffix("/")
        document = _body(
            await self._transport(f"{base}/.well-known/openid-configuration")
        )
        algorithms = document.get("id_token_signing_alg_values_supported", ["RS256"])
        if (
            document.get("issuer") != self.issuer
            or not isinstance(algorithms, list)
            or "RS256" not in algorithms
        ):
            raise _Invalid
        end_session = document.get("end_session_endpoint")
        return Endpoints(
            authorization=_https(document.get("authorization_endpoint")),
            token=_https(document.get("token_endpoint")),
            jwks=_https(document.get("jwks_uri")),
            end_session=None if end_session is None else _https(end_session),
        )
