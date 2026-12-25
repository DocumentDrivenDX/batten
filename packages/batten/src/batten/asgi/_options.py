from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace

from batten.contracts import Actor, AuditFacts, Observations, audit_facts, audited
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

WINDOW_SECONDS = 60.0
PREFLIGHT_METHODS = ("GET", "HEAD")
PREFLIGHT_HEADERS = frozenset({"content-type", "traceparent"})
MAX_AGE_SECONDS = 600
OPERATION = "ingress:options"
_ORIGIN = re.compile(r"https?://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?")


@dataclass(frozen=True)
class CorsPolicy:
    origins: frozenset[str]
    credentials: bool = False

    def __post_init__(self) -> None:
        if not self.origins or any(
            _ORIGIN.fullmatch(origin) is None for origin in self.origins
        ):
            raise ValueError(
                "a CORS policy names exact origins, such as https://a.test"
            )

    @classmethod
    def declared(cls, origins: str, credentials: str = "false") -> CorsPolicy:
        if credentials not in {"true", "false"}:
            raise ValueError("CORS credentials must be true or false")
        names = frozenset(item.strip() for item in origins.split(",") if item.strip())
        return cls(names, credentials == "true")


class OptionsAnswer:
    def __init__(
        self,
        app: ASGIApp,
        *,
        log: Callable[[], Observations | None],
        policy: CorsPolicy | None = None,
        on_start: Callable[[], None] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app, self._log, self._policy = app, log, policy
        self._on_start, self._monotonic = on_start, monotonic
        self._count, self._since = 0, 0.0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" and self._on_start is not None:
            self._on_start()
        if scope["type"] != "http":
            await self._app(scope, receive, send)
        elif scope["method"] == "OPTIONS":
            await self._answer(scope, send)
        else:
            origin = self._allowed(Headers(scope=scope))
            await self._app(
                scope, receive, send if origin is None else self._marked(origin, send)
            )

    async def drain(self) -> None:
        await self._flush(self._monotonic())

    def _allowed(self, headers: Headers) -> str | None:
        origin = headers.get("origin")
        if self._policy is not None and origin in self._policy.origins:
            return origin
        return None

    def _marked(self, origin: str, send: Send) -> Send:
        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.append("vary", "origin")
                headers["access-control-allow-origin"] = origin
                if self._policy is not None and self._policy.credentials:
                    headers["access-control-allow-credentials"] = "true"
            await send(message)

        return sending

    async def _answer(self, scope: Scope, send: Send) -> None:
        await self._note()
        headers = Headers(scope=scope)
        sent = [(b"cache-control", b"no-store")]
        origin = self._allowed(headers)
        if self._policy is not None:
            sent.append((b"vary", b"origin"))
        wanted = headers.get("access-control-request-method")
        asked = {
            item.strip().lower()
            for item in headers.get("access-control-request-headers", "").split(",")
            if item.strip()
        }
        if (
            origin is not None
            and self._policy is not None
            and wanted in PREFLIGHT_METHODS
            and asked <= PREFLIGHT_HEADERS
        ):
            sent += [
                (b"access-control-allow-origin", origin.encode()),
                (
                    b"access-control-allow-methods",
                    ", ".join(PREFLIGHT_METHODS).encode(),
                ),
                (b"access-control-max-age", str(MAX_AGE_SECONDS).encode()),
            ]
            if asked:
                sent.append((
                    b"access-control-allow-headers",
                    ", ".join(sorted(asked)).encode(),
                ))
            if self._policy.credentials:
                sent.append((b"access-control-allow-credentials", b"true"))
        await send({"type": "http.response.start", "status": 204, "headers": sent})
        await send({"type": "http.response.body", "body": b""})

    async def _note(self) -> None:
        now = self._monotonic()
        if self._count and now - self._since >= WINDOW_SECONDS:
            await self._flush(now)
        if not self._count:
            self._since = now
        self._count += 1

    async def _flush(self, now: float) -> None:
        log = self._log()
        if log is None or not self._count:
            return
        count, seconds = self._count, round(now - self._since)
        self._count = 0
        attributes: dict[str, str | int | bool] = {
            "answered": count,
            "window_seconds": seconds,
        }
        try:
            with audited(replace(audit_facts() or AuditFacts(), attributes=attributes)):
                await log.capture(
                    Actor("unauthenticated", kind="service"),
                    OPERATION,
                    uuid.uuid4().hex,
                    "answered",
                    False,
                )
        except (OSError, RuntimeError):
            pass
