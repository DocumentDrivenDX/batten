"""Tether's web API mounted behind the host's gate (CONTRACT-033 HTTP).

Batten does not rewrite Tether's routes. It supplies the `Authenticator`, which returns the
actor the host's gate already resolved, and the host's exact origin."""

from __future__ import annotations

import json
from collections.abc import Callable

from batten.contracts import Actor as HostActor
from starlette.requests import Request
from starlette.routing import Mount
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from tether_web_api import ApiFailure, ApiSettings, Authenticator, create_api

from tether.client import Actor, ExecutionDenied

from ._follow import UNRECORDED, streaming
from ._identity import Token, tether_actor
from ._runtime import AgentRuntime
from ._turns import Lend, lending

Resolve = Callable[[Request], HostActor | None]
Roles = Callable[[HostActor], frozenset[str]]
FAILED = (
    b"event: stream_failed\n"
    b'data: {"type":"stream_failed","reason":"audit_unavailable"}\n\n'
)
"""The last event of a stream that stopped because a row could not be written. Batten adds it, as
Tether ends every stream in the same quiet way. It holds nothing of the session."""


class HostAuthenticator:
    """`tether_web_api.Authenticator` over the host's own request gate.

    `resolve` is the host's session lookup (the signed-in session, after the gate's exact
    `Origin` check on non-GET requests). `x-batten-actor` can only refuse: when sent, it must
    name the resolved subject."""

    def __init__(
        self,
        resolve: Resolve,
        roles: Roles | None = None,
        token: Callable[[Request], Token | None] | None = None,
    ) -> None:
        self._resolve, self._roles, self._token = resolve, roles, token

    async def actor_for(self, request: Request) -> Actor:
        actor = self._resolve(request)
        if actor is None:
            raise ApiFailure(401, "unauthenticated")
        sent = request.headers.getlist("x-batten-actor")
        if sent and sent != [actor.subject]:
            raise ApiFailure(409, "actor_changed")
        roles = self._roles(actor) if self._roles is not None else frozenset()
        token = self._token(request) if self._token is not None else None
        return tether_actor(actor, roles=roles, token=token)


def mount_api(
    runtime: AgentRuntime,
    authenticator: Authenticator,
    *,
    origin: str,
    path: str = "/api",
    prefix: str = "/agent",
    lend: Lend | None = None,
) -> Mount:
    """A route for the application's app: Tether's API at `<path><prefix>`, by default
    `/apps/<slug>/api/agent` once the registry mounts the application. `lend` is entered
    as a request starts a turn, and what it yields is called when the turn has ended."""
    api = create_api(
        clients=runtime.clients if lend is None else lending(runtime.clients, lend),
        authenticator=authenticator,
        settings=ApiSettings(api_prefix=prefix, allowed_origins=(origin,)),
    )

    async def served(scope: Scope, receive: Receive, send: Send) -> None:
        # Tether's event route reads the session again for every event it sends.
        # The whole path is compared, as another route's parameter may end the same way.
        events = f"{scope.get('root_path', '')}{prefix}/events"
        if scope["type"] == "http" and scope["path"] == events:
            await _follow(api, scope, receive, send)
        else:
            await api(scope, receive, send)

    return Mount(path, app=served)


async def _follow(api: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
    """Tether asks its last gate for an event and then sends it, so the event's row is written
    here, between the two."""
    with streaming() as stream:

        async def recorded(message: Message) -> None:
            if message["type"] == "http.response.body":
                event = _event(message.get("body", b""))
                if event is not None:
                    await stream.sent(*event)
                elif stream.unrecorded:  # the opening row failed
                    raise ExecutionDenied(UNRECORDED)
            await send(message)

        try:
            await api(scope, receive, recorded)
        except Exception:
            if not stream.unrecorded:
                raise
            await send({
                "type": "http.response.body",
                "body": FAILED,
                "more_body": False,
            })


def _event(body: bytes) -> tuple[str, str | None] | None:
    """The name and session of the one event Tether puts in a part of the body. A heartbeat is
    a comment, not an event: its gates are asked and it has no row."""
    if not body.startswith(b"event: "):
        return None
    lines = body.decode().split("\n")
    data = json.loads(next(x for x in lines if x.startswith("data: "))[6:])
    session = data.get("session_id") or data.get("summary", {}).get("id")
    return lines[0].removeprefix("event: "), session
