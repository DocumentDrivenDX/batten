"""Tether's web API mounted behind the host's gate (CONTRACT-033 HTTP)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from tether.client.postgres import PostgresResources

LOG = logging.getLogger("batten.agents")
RECOVERY_SECONDS = 30.0

Resolve = Callable[[Request], HostActor | None]
Roles = Callable[[HostActor], frozenset[str]]
Admitted = Callable[[HostActor], Awaitable[bool]]
FAILED = (
    b"event: stream_failed\n"
    b'data: {"type":"stream_failed","reason":"audit_unavailable"}\n\n'
)


class HostAuthenticator:
    """`tether_web_api.Authenticator` over the host's own request gate; a sent
    `x-batten-actor` must name the resolved subject or the request is refused 409."""

    def __init__(
        self,
        resolve: Resolve,
        roles: Roles | None = None,
        token: Callable[[Request], Token | None] | None = None,
        *,
        admitted: Admitted | None = None,
    ) -> None:
        self._resolve, self._roles, self._token = resolve, roles, token
        self._admitted = admitted

    async def actor_for(self, request: Request) -> Actor:
        actor = self._resolve(request)
        if actor is None:
            raise ApiFailure(401, "unauthenticated")
        if self._admitted is not None and not await self._admitted(actor):
            raise ApiFailure(403, "denied")
        sent = request.headers.getlist("x-batten-actor")
        if sent and sent != [actor.subject]:
            raise ApiFailure(409, "actor_changed")
        roles = self._roles(actor) if self._roles is not None else frozenset()
        token = self._token(request) if self._token is not None else None
        return tether_actor(actor, roles=roles, token=token)


class _Recovering:
    def __init__(
        self,
        inner: Authenticator,
        store: PostgresResources,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner, self._store, self._clock = inner, store, clock
        self._asked: dict[str, float] = {}

    async def actor_for(self, request: Request) -> Actor:
        actor = await self._inner.actor_for(request)
        now = self._clock()
        if now - self._asked.get(actor.id, -RECOVERY_SECONDS) >= RECOVERY_SECONDS:
            if len(self._asked) >= 4096:
                self._asked.clear()
            self._asked[actor.id] = now
            try:
                await self._store.recover_owner(actor)
            except Exception as error:
                LOG.warning("agent turns not recovered: %s", type(error).__name__)
        return actor


def mount_api(
    runtime: AgentRuntime,
    authenticator: Authenticator,
    *,
    origin: str,
    path: str = "/api",
    prefix: str = "/agent",
    lend: Lend | None = None,
    store: PostgresResources | None = None,
) -> Mount:
    api = create_api(
        clients=runtime.clients if lend is None else lending(runtime.clients, lend),
        authenticator=authenticator
        if store is None
        else _Recovering(authenticator, store),
        settings=ApiSettings(api_prefix=prefix, allowed_origins=(origin,)),
    )

    async def served(scope: Scope, receive: Receive, send: Send) -> None:
        events = f"{scope.get('root_path', '')}{prefix}/events"
        if scope["type"] == "http" and scope["path"] == events:
            await _follow(api, scope, receive, send)
        else:
            await api(scope, receive, send)

    return Mount(path, app=served)


async def _follow(api: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
    with streaming() as stream:

        async def recorded(message: Message) -> None:
            if message["type"] == "http.response.body":
                event = _event(message.get("body", b""))
                if event is not None:
                    await stream.sent(*event)
                elif stream.unrecorded:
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
    if not body.startswith(b"event: "):
        return None
    lines = body.decode().split("\n")
    data = json.loads(next(x for x in lines if x.startswith("data: "))[6:])
    session = data.get("session_id") or data.get("summary", {}).get("id")
    return lines[0].removeprefix("event: "), session
