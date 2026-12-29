from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import asdict
from functools import partial

from batten.contracts import Actor, Observations
from batten.realtime import Broker, RealtimeError, Subscription
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import BaseRoute, Route

__all__ = ["Audit", "audit_to", "events_route"]

LOG = logging.getLogger("batten.realtime")

Audit = Callable[[Actor, str, str], Awaitable[None]]
"""`audit(actor, channel, outcome)` for `realtime:subscribe:<channel>`: `ok`, a refusal code, or
`revoked` when the stream ended because the viewer lost access. Never the payload."""


def audit_to(observations: Observations) -> Audit:

    async def audit(actor: Actor, channel: str, outcome: str) -> None:
        operation, invocation = (
            f"realtime:subscribe:{channel}",
            f"sub-{uuid.uuid4().hex}",
        )
        await observations.capture(actor, operation, invocation, outcome, False)

    return audit


UNAVAILABLE = "entitlement_unavailable"
_STATUS = {"unknown_channel": 404, "backpressure": 429}


async def _frames(
    request: Request,
    sub: Subscription,
    keepalive: float,
    admitted: Callable[[], Awaitable[bool]],
    revoked: Callable[[], Awaitable[None]],
) -> AsyncIterator[bytes]:
    checked = time.monotonic()
    try:
        yield b": open\n\n"
        while not sub.closed and not await request.is_disconnected():
            message = await sub.receive(keepalive)
            if time.monotonic() - checked >= keepalive:
                checked = time.monotonic()
                if not await admitted() or not await sub.recheck():
                    with suppress(Exception):
                        await revoked()
                    return
            if message is not None:
                body = {**asdict(message), "at": message.at.isoformat()}
                yield f"event: message\ndata: {json.dumps(body)}\n\n".encode()
            elif not sub.closed:
                yield b": keepalive\n\n"
        if sub.closed:
            yield b": closed\n\n"
    finally:
        sub.close()


Admitted = Callable[[Actor], Awaitable[bool]]


async def _standing(admitted: Admitted | None, actor: Actor) -> bool:
    try:
        return admitted is None or await admitted(actor)
    except Exception as error:
        LOG.warning("realtime viewer not admitted: %s", type(error).__name__)
        return False


def _resolve(
    resolve: Callable[[Request], Actor | None], request: Request
) -> Actor | None:
    try:
        return resolve(request)
    except Exception as error:
        LOG.warning("realtime viewer not resolved: %s", type(error).__name__)
        return None


async def _still(
    resolve: Callable[[Request], Actor | None],
    admitted: Admitted | None,
    request: Request,
    actor: Actor,
) -> bool:
    if _resolve(resolve, request) != actor:
        return False
    return await _standing(admitted, actor)


async def _note(audit: Audit | None, actor: Actor, channel: str, outcome: str) -> None:
    if audit is not None:
        await audit(actor, channel, outcome)


async def _quiet(audit: Audit | None, actor: Actor, channel: str, outcome: str) -> None:
    with suppress(Exception):
        await _note(audit, actor, channel, outcome)


def events_route(
    broker: Broker,
    resolve: Callable[[Request], Actor | None],
    path: str = "/api/realtime/{channel}",
    keepalive: float = 15.0,
    audit: Audit | None = None,
    *,
    admitted: Admitted | None = None,
    person: Callable[[Actor], str | None] | None = None,
) -> BaseRoute:

    async def events(request: Request) -> Response:
        actor = _resolve(resolve, request)
        if actor is None or not await _standing(admitted, actor):
            return JSONResponse({"code": "denied"}, status_code=403)
        channel = request.path_params["channel"]
        who = None if person is None else person(actor)
        if person is not None and who is None:
            await _quiet(audit, actor, channel, UNAVAILABLE)
            return JSONResponse({"code": UNAVAILABLE}, status_code=403)
        try:
            sub = await broker.subscribe(channel, actor.subject, who)
        except RealtimeError as error:
            await _quiet(audit, actor, channel, error.code)
            status = _STATUS.get(error.code, 403)
            return JSONResponse({"code": error.code}, status_code=status)
        try:
            await _note(audit, actor, channel, "ok")
        except Exception as error:
            sub.close()
            LOG.warning("realtime subscribe not recorded: %s", type(error).__name__)
            return JSONResponse({"code": "audit_unavailable"}, status_code=503)
        except BaseException:
            sub.close()
            raise
        return StreamingResponse(
            _frames(
                request,
                sub,
                keepalive,
                partial(_still, resolve, admitted, request, actor),
                partial(_quiet, audit, actor, channel, "revoked"),
            ),
            media_type="text/event-stream",
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    return Route(path, events)
