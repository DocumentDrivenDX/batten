"""Tether's web API mounted behind the host's gate (CONTRACT-033 HTTP).

Batten does not rewrite Tether's routes. It supplies the `Authenticator`, which returns the
actor the host's gate already resolved, and the host's exact origin."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext

from batten.contracts import Actor as HostActor
from starlette.requests import Request
from starlette.routing import Mount
from starlette.types import Receive, Scope, Send
from tether_web_api import ApiFailure, ApiSettings, Authenticator, create_api

from tether.client import Actor

from ._follow import streaming
from ._identity import Token, tether_actor
from ._runtime import AgentRuntime
from ._turns import Lend, lending

Resolve = Callable[[Request], HostActor | None]
Roles = Callable[[HostActor], frozenset[str]]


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
        stream = scope["type"] == "http" and scope["path"] == events
        with streaming() if stream else nullcontext():
            await api(scope, receive, send)

    return Mount(path, app=served)
