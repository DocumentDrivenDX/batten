from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping

from batten.asgi import IngressDenials, OptionsAnswer, cors_from_environment
from batten.contracts import Actor, Observations, correlated
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ._join import JOIN_PATH, SCRIPT_PATH, join_response
from .identity import TOKEN_HEADER, DatabricksPersonIdentities

NO_STORE = {"cache-control": "no-store", "x-content-type-options": "nosniff"}
BODIES = {"http.response.body", "http.response.zerocopysend"}


def _until_sent(send: Send, end: Callable[[], None]) -> Send:
    async def sending(message: Message) -> None:
        kind = message["type"]
        more = kind != "http.response.pathsend" and (
            kind not in BODIES or message.get("more_body", False)
        )
        if not more:
            end()
        try:
            await send(message)
        except BaseException:
            end()
            raise

    return sending


def _until_gone(receive: Receive, end: Callable[[], None]) -> Receive:
    async def receiving() -> Message:
        message = await receive()
        if message["type"] == "http.disconnect":
            end()
        return message

    return receiving


class RequestGate:
    def __init__(
        self,
        app: ASGIApp,
        identities: DatabricksPersonIdentities,
        hostname: str,
        origin: str,
        log: Callable[[], Observations | None],
        headers: Mapping[str, str],
        invalid_as_400: bool = True,
    ) -> None:
        self._app, self._log, self._headers = app, log, headers
        self._identities, self._hostname, self._origin = identities, hostname, origin
        self._invalid_as_400 = invalid_as_400
        self._denials: tuple[Observations, IngressDenials] | None = None

    async def note(self, reason: str) -> None:
        log = self._log()
        if log is not None:
            if self._denials is None or self._denials[0] is not log:
                self._denials = (log, IngressDenials(log))
            await self._denials[1].refuse(reason)

    async def refuse(self, reason: str) -> Response:
        await self.note(reason)
        return JSONResponse(
            {"status": "denied", "code": "denied"}, status_code=403, headers=NO_STORE
        )

    async def refusal(self, request: Request) -> tuple[Actor | None, str | None]:
        found = self._identities.identify(request)
        if not isinstance(found, Actor):
            return None, found
        if request.headers.getlist("x-forwarded-host") != [self._hostname]:
            return None, "host"
        if request.method not in {"GET", "HEAD"} and request.headers.getlist(
            "origin"
        ) != [self._origin]:
            return None, "origin"
        reason = await self._identities.refusal(
            found, self._identities.token_of(request)
        )
        return (found, None) if reason is None else (None, reason)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
        elif scope["type"] == "http":
            await self._http(scope, receive, send)
        else:
            await self.note("websocket")
            await receive()
            await send({"type": "websocket.close", "code": 1008})

    async def _http(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False

        async def sending(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                MutableHeaders(scope=message).update(self._headers)
            await send(message)

        if scope["path"] in {JOIN_PATH, SCRIPT_PATH} and self._identities.invited:
            joined = await join_response(
                Request(scope, receive),
                self._identities,
                self._hostname,
                self._origin,
                self.refuse,
            )
            await joined(scope, receive, sending)
            return
        request = Request(scope)
        actor, reason = await self.refusal(request)
        if actor is None:
            refused = await self.refuse(reason or "unknown")
            await refused(scope, receive, sending)
            return
        request.state.actor = actor
        token = self._identities.token_of(request)
        door = self._identities.invited
        if door is not None and door.only(self._identities, actor.subject):
            token = None
        kept = [
            (name, value)
            for name, value in scope["headers"]
            if name.lower() != TOKEN_HEADER.encode()
        ]
        try:
            with (
                correlated(request.headers.getlist("traceparent")),
                self._identities.vault.hold(actor, token) as end,
            ):
                await self._app(
                    {**scope, "headers": kept},
                    _until_gone(receive, end),
                    _until_sent(sending, end),
                )
        except (ValueError, RecursionError):
            if started or not self._invalid_as_400:
                raise
            await JSONResponse({"status": "invalid"}, status_code=400)(
                scope, receive, sending
            )


def answer_options(
    app: Starlette, log: Callable[[], Observations | None]
) -> Callable[[], Awaitable[None]]:
    policy = cors_from_environment()
    built: list[OptionsAnswer] = []

    def outermost(app: ASGIApp) -> ASGIApp:
        built.append(OptionsAnswer(app, log=log, policy=policy))
        return built[-1]

    app.add_middleware(outermost)

    async def drain() -> None:
        for answer in built:
            await answer.drain()

    return drain


__all__ = ["RequestGate", "answer_options"]
