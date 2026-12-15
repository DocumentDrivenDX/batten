"""The realtime stream route of a deployed host: for an operator broker, and for the broker
the host builds from the stores binding's audiences (its relay needs the connection source,
which exists only once the app has started)."""

from __future__ import annotations

from collections.abc import Callable

from batten.contracts import Actor, Observations
from batten.realtime import Broker
from batten.realtime.sse import audit_to, events_route
from starlette.requests import Request
from starlette.routing import BaseRoute

from ._capabilities import DatabricksBindings


def realtime_route(
    broker: Broker,
    keepalive: float,
    log: Callable[[], Observations],
    path: str = "/api/realtime/{channel}",
) -> BaseRoute:
    """The stream for declared channels, as the person `RequestGate` verified."""

    def admitted(request: Request) -> Actor | None:
        return getattr(request.state, "actor", None)

    async def audit(actor: Actor, channel: str, outcome: str) -> None:
        await audit_to(log())(actor, channel, outcome)

    return events_route(broker, admitted, path, keepalive, audit)


def host_built_route(
    live: DatabricksBindings | None,
    given: DatabricksBindings | None,
    keepalive: float,
    log: Callable[[], Observations],
) -> list[BaseRoute]:
    """The route for a broker the host built (`live`) that the operator did not give."""
    if live is None or live.realtime is None:
        return []
    if given is not None and live.realtime is given.realtime:
        return []
    return [realtime_route(live.realtime.broker, keepalive, log)]
