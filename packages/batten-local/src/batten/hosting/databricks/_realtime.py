"""The realtime stream route of a deployed host: for an operator broker, and for the broker
the host builds from the stores binding's audiences (its relay needs the connection source,
which exists only once the app has started)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast

from batten.contracts import Actor, Observations
from batten.realtime import Broker
from batten.realtime.sse import audit_to, events_route
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from ._capabilities import DatabricksBindings
from ._gate import NO_STORE

Admitted = Callable[[Actor], Awaitable[bool]]


def realtime_route(
    broker: Broker,
    keepalive: float,
    log: Callable[[], Observations],
    path: str = "/api/realtime/{channel}",
    *,
    admitted: Admitted | None = None,
) -> BaseRoute:
    """The stream for declared channels, as the person `RequestGate` verified. With
    `admitted`, the host's `still_admitted`, the stream asks whether the person is still
    admitted when it opens and at each recheck, before the audience and the ledger; a person
    a group no longer admits gets the gate's uniform 403, or their open stream ends as
    `revoked`. The reason is in the audit record only."""

    def person(request: Request) -> Actor | None:
        return getattr(request.state, "actor", None)

    async def audit(actor: Actor, channel: str, outcome: str) -> None:
        await audit_to(log())(actor, channel, outcome)

    route = events_route(broker, person, path, keepalive, audit, admitted=admitted)
    if admitted is None:
        return route
    inner = cast(Route, route).endpoint

    async def gated(request: Request) -> Response:
        actor = person(request)
        if actor is not None and not await admitted(actor):
            return JSONResponse(
                {"status": "denied", "code": "denied"},
                status_code=403,
                headers=NO_STORE,
            )
        return await inner(request)

    return Route(path, gated)


def host_built_route(
    live: DatabricksBindings | None,
    given: DatabricksBindings | None,
    keepalive: float,
    log: Callable[[], Observations],
    *,
    admitted: Admitted | None = None,
) -> list[BaseRoute]:
    """The route for a broker the host built (`live`) that the operator did not give."""
    if live is None or live.realtime is None:
        return []
    if given is not None and live.realtime is given.realtime:
        return []
    return [realtime_route(live.realtime.broker, keepalive, log, admitted=admitted)]
