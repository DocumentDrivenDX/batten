"""The request gate: who may reach the app, and the token held for the request."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from batten.asgi import IngressDenials
from batten.contracts import Actor, Observations, correlated
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ._join import JOIN_PATH, SCRIPT_PATH, join_response
from .identity import TOKEN_HEADER, DatabricksPersonIdentities

NO_STORE = {"cache-control": "no-store", "x-content-type-options": "nosniff"}
BODIES = {"http.response.body", "http.response.zerocopysend"}


def _until_sent(send: Send, end: Callable[[], None]) -> Send:
    """`send` that calls `end` before the last part of a response, or when sending fails."""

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
    """`receive` that calls `end` when it reports that the client has left."""

    async def receiving() -> Message:
        message = await receive()
        if message["type"] == "http.disconnect":
            end()
        return message

    return receiving


class RequestGate:
    """ASGI middleware that admits a forwarded person, or refuses with one uniform 403.

    The reason class (`absent`, `ambiguous`, `malformed`, `unknown`, `mismatch`, `host`,
    `origin`, `unverified`, `websocket`, and where a group admits people `no_admitting_group`,
    `pin_unavailable` and `audit_unavailable`) goes to the audit log as `identity:refused`; the
    response never says why, and neither the log nor the response carries a header value or
    the token. Each reason is recorded at most ten times a minute, so a stranger cannot fill
    the record.

    An admitted request carries the person as `request.state.actor` and no longer carries the
    token header. The token is held for that person until the last part of the response is
    handed over, or the client is seen to have left. Work after that does not have it. The
    token of a person only an invitation admits is never held (SD-034 5.8).
    A WebSocket is refused: nothing checks a message on one after it opens.

    Where invitations admit people, `/_batten/join` and its script are answered here for a
    forwarded person whom nothing admits yet (`_join.py`), and nothing else is."""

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
        """`headers` are set on every response. With `invalid_as_400`, a `ValueError` from a
        handler is the caller's mistake; an application with its own routes turns it off."""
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
        # Handlers and logs below this point never see the token header.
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


__all__ = ["RequestGate"]
