"""Server-sent events for a viewer's own session: the browser's way to subscribe."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict

from batten.contracts import Actor
from batten.realtime import Broker, RealtimeError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import BaseRoute, Route

__all__ = ["events_route"]


def events_route(
    broker: Broker,
    resolve: Callable[[Request], Actor | None],
    path: str = "/api/realtime/{channel}",
    keepalive: float = 15.0,
) -> BaseRoute:
    """`GET <path>` streams a channel to the viewer `resolve(request)` identifies."""

    async def events(request: Request) -> Response:
        actor = resolve(request)
        if actor is None:
            return JSONResponse({"code": "denied"}, status_code=403)
        try:
            sub = await broker.subscribe(request.path_params["channel"], actor.subject)
        except RealtimeError as error:
            status = 404 if error.code == "unknown_channel" else 403
            return JSONResponse({"code": error.code}, status_code=status)

        async def stream() -> AsyncIterator[bytes]:
            try:
                yield b": open\n\n"
                while not sub.closed and not await request.is_disconnected():
                    message = await sub.receive(keepalive)
                    if message is None:
                        yield b": keepalive\n\n"
                        continue
                    body = {**asdict(message), "at": message.at.isoformat()}
                    yield f"event: message\ndata: {json.dumps(body)}\n\n".encode()
            finally:
                sub.close()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"cache-control": "no-store"},
        )

    return Route(path, events)
