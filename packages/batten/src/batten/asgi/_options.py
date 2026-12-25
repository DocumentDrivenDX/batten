from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import replace

from batten.contracts import Actor, AuditFacts, Observations, audit_facts, audited
from starlette.types import ASGIApp, Receive, Scope, Send

WINDOW_SECONDS = 60.0
OPERATION = "ingress:options"


class OptionsAnswer:
    def __init__(
        self,
        app: ASGIApp,
        *,
        log: Callable[[], Observations | None],
        on_start: Callable[[], None] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app, self._log = app, log
        self._on_start, self._monotonic = on_start, monotonic
        self._count, self._since = 0, 0.0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" and self._on_start is not None:
            self._on_start()
        if scope["type"] == "http" and scope["method"] == "OPTIONS":
            await self._note()
            await send({
                "type": "http.response.start",
                "status": 204,
                "headers": [(b"cache-control", b"no-store")],
            })
            await send({"type": "http.response.body", "body": b""})
        else:
            await self._app(scope, receive, send)

    async def drain(self) -> None:
        await self._flush(self._monotonic())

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
