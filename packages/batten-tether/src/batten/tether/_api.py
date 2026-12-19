"""Tether's web API mounted behind the host's gate (CONTRACT-033 HTTP).

Batten does not rewrite Tether's routes. It supplies the `Authenticator`, which returns the
actor the host's gate already resolved, and the host's exact origin."""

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
"""The last event of a stream that stopped because a row could not be written. Batten adds it, as
Tether ends every stream in the same quiet way. It holds nothing of the session."""


class HostAuthenticator:
    """`tether_web_api.Authenticator` over the host's own request gate.

    `resolve` is the host's session lookup (the signed-in session, after the gate's exact
    `Origin` check on non-GET requests). `x-batten-actor` can only refuse: when sent, it must
    name the resolved subject. `admitted`, when given, is asked as well each time: a host whose
    `resolve` returns the actor stored when the request began uses it to learn that the person is
    no longer admitted, so a stream that stays open ends at its next event or heartbeat. Its
    refusal is 403 `denied`, as the host's gate answers, not 401: the person did sign in."""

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
    """The host's authenticator, which also finds the person's turns that a process left
    behind when it died. Their leases have expired; marked interrupted, they can be resumed."""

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
            except Exception as error:  # the request itself meets the same store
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
    """A route for the application's app: Tether's API at `<path><prefix>`, by default
    `/apps/<slug>/api/agent` once the registry mounts the application. `lend` is entered
    as a request starts a turn, and what it yields is called when the turn has ended.
    With `store`, the PostgreSQL store the runtime keeps its sessions in, a turn whose process
    died becomes `interrupted`, and can be resumed, once its lease has expired and its owner
    uses the API again."""
    api = create_api(
        clients=runtime.clients if lend is None else lending(runtime.clients, lend),
        authenticator=authenticator
        if store is None
        else _Recovering(authenticator, store),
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
