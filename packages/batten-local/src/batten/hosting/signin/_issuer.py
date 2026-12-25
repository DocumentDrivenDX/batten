from __future__ import annotations

import asyncio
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
from ._wire import strict_object

KEYS_DEFAULT_SECONDS = 3600.0
KEYS_MIN_SECONDS = 300.0
KEYS_MAX_SECONDS = 24 * 3600.0
DISCOVERY_SECONDS = 24 * 3600.0
FETCH_INTERVAL_SECONDS = 300.0
BACKOFF_START_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 60.0
_MAX_AGE = re.compile(r"(?:^|,)\s*max-age\s*=\s*(\d{1,10})\s*(?:,|$)", re.IGNORECASE)


class _Invalid(Exception):
    def __init__(self, reason: str = "document", status: int | None = None) -> None:
        super().__init__(reason)
        self.reason, self.status = reason, status


@dataclass(frozen=True)
class Failure:
    reason: str
    status: int | None


@dataclass(frozen=True)
class Endpoints:
    authorization: str
    token: str
    jwks: str
    end_session: str | None
    iss_parameter: bool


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
    if answer.status != 200:
        raise _Invalid("status", answer.status)
    try:
        return strict_object(answer.body)
    except ValueError:
        raise _Invalid("document", answer.status) from None


def _lifetime(answer: Answer) -> float:
    found = _MAX_AGE.search(answer.headers.get("cache-control", ""))
    seconds = float(found.group(1)) if found else KEYS_DEFAULT_SECONDS
    return min(max(seconds, KEYS_MIN_SECONDS), KEYS_MAX_SECONDS)


def _failure(error: Exception) -> Failure:
    if isinstance(error, _Invalid):
        return Failure(error.reason, error.status)
    if isinstance(error, TransportError):
        return Failure("transport", None)
    return Failure("error", None)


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
        changed: Callable[[Endpoints, Endpoints], None] | None = None,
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
        self._changed = changed
        self._failure: Failure | None = None
        self._due = 0.0
        self._backoff = BACKOFF_START_SECONDS / 2
        self._flight: asyncio.Future[None] | None = None
        self._attempted: float | None = None
        self._endpoints: Endpoints | None = None
        self._endpoints_until = 0.0
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        self._fetched = False

    @property
    def ready(self) -> bool:
        return self._fetched

    @property
    def failure(self) -> Failure | None:
        return self._failure

    @property
    def endpoints(self) -> Endpoints | None:
        return self._endpoints

    async def run(self) -> None:
        try:
            while True:
                await self._sleep(await self.tick())
        finally:
            if self._flight is not None:
                self._flight.cancel()

    async def tick(self) -> float:
        if self._clock() >= self._due:
            await self._fetch()
        return max(self._due - self._clock(), 0.0)

    async def verify(self, token: str, nonce: str) -> IdToken:
        if not nonce:
            raise ValueError("a nonce is required")
        try:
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
        except Refused:
            raise
        except Exception:
            raise Refused("token_malformed") from None

    async def _key(self, kid: str) -> rsa.RSAPublicKey:
        if not self._fetched:
            raise Refused("issuer_keys")
        if kid not in self._keys and self._may_fetch(self._clock()):
            await self._fetch()
        key = self._keys.get(kid)
        if key is None:
            raise Refused("token_signature")
        return key

    def _may_fetch(self, now: float) -> bool:
        return self._attempted is None or now - self._attempted >= self._interval

    async def _fetch(self) -> None:
        if self._flight is None or self._flight.done():
            now = self._clock()
            self._attempted = now
            self._flight = asyncio.ensure_future(self._refresh(now))
        await asyncio.shield(self._flight)

    async def _refresh(self, now: float) -> None:
        try:
            endpoints, rediscovered = await self._held(now)
            answer = await self._transport(endpoints.jwks)
            keys = key_set(_body(answer))
        except Exception as error:
            self._failure = _failure(error)
            self._retry(now)
            return
        self._failure = None
        self._keys = keys
        self._fetched = True
        if not rediscovered:
            self._retry(now)
            return
        self._due = min(now + _lifetime(answer), self._endpoints_until)
        self._backoff = BACKOFF_START_SECONDS / 2

    async def _held(self, now: float) -> tuple[Endpoints, bool]:
        held = self._endpoints
        if held is not None and now < self._endpoints_until:
            return held, True
        try:
            found = await self._discover()
        except Exception:
            if held is None:
                raise
            return held, False
        self._endpoints, self._endpoints_until = found, now + DISCOVERY_SECONDS
        if held is not None and held != found and self._changed is not None:
            try:
                self._changed(held, found)
            except Exception:
                pass
        return found, True

    def _retry(self, now: float) -> None:
        self._backoff = min(self._backoff * 2, BACKOFF_MAX_SECONDS)
        self._due = now + self._backoff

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
            iss_parameter=document.get("authorization_response_iss_parameter_supported")
            is True,
        )
