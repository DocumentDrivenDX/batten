"""Realtime channels on a Databricks host where a workspace group admits people (SD-022
slice 4), on local PostgreSQL 18 with a fake workspace, a fake worker and the host's clock
moved by hand. The keepalive is short, so the recheck needs no long wait.

Ana is on no roster: the group `GROUP` admits her. The broker is the operator's, whose access
lets anybody in, so only the route's own question can end her stream. Nothing here ran
against a workspace."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import httpx2 as httpx
import pytest
from _stream import eventually, free_port, serving
from batten.capabilities import RealtimeBindingConfig
from batten.contracts import Actor, Observations
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _serving, embedded
from batten.hosting.databricks._capabilities import DatabricksBindings, with_realtime
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._realtime import realtime_route
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.realtime import Broker
from batten.realtime import parse_channels as parse_realtime
from pgsupport import LOGIN, PgServer
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Mount
from starlette.testclient import TestClient
from test_databricks_admission import (
    ADMITS,
    NOBODY,
    OTHER,
    ROLES,
    STORES,
    WINDOW,
    cohort,
)
from test_databricks_admission_host import HOST, Host, headers
from test_databricks_capabilities import DurableStore
from test_databricks_capabilities import deploy as capabilities_deploy
from test_databricks_groups import GROUP
from test_databricks_jobs_deployment import build
from test_databricks_notify_realtime import family, stores
from test_databricks_realtime import ask_and_approve, staged
from test_local_realtime import Reader

REALTIME = {"channels": [{"id": "invoices", "payload": "invoice-event"}]}
KEEPALIVE = 0.1
ANA = {"email": "ana@example.org", "user": "11@456"}
UNIFORM = {"status": "denied", "code": "denied"}
COMPONENTS = ["audit", "identity"]
OPERATOR, BUILT, EMBEDDED = "operator broker", "host broker", "embedded host"


class Anyone:
    """The access of a broker the operator supplies, which knows nobody's groups."""

    async def allowed(self, subject: str, channel: str) -> bool:
        return True


def application(
    host: Host, kind: str, bindings: DatabricksBindings, deployment: Deployment
) -> Starlette:
    """The standalone host's application, or one of the operator's that embeds the host."""
    if kind != EMBEDDED:
        return standalone.create_app(
            deployment,
            host.server.conninfo(LOGIN, host.database),
            f"https://{HOST}",
            host.path / "audit",
            bindings,
            KEEPALIVE,
            host.verify,
        )
    batten = EmbeddedHost(
        deployment,
        host.server.conninfo(LOGIN, host.database),
        origin=f"https://{HOST}",
        audit=host.path / "audit",
        verifier=host.verify,
        bindings=bindings,
        realtime_keepalive=KEEPALIVE,
    )

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with batten.open():
            yield

    app = Starlette(lifespan=lifespan, routes=[Mount("/api", app=batten.api)])
    app.add_middleware(batten.gate)
    return app


@asynccontextmanager
async def served(
    host: Host, monkeypatch: pytest.MonkeyPatch, kind: str = OPERATOR
) -> AsyncGenerator[tuple[Broker, httpx.AsyncClient]]:
    """A host where the group admits Ana. With the host broker the stores binding declares
    the audience and the host builds the broker; otherwise the operator's broker serves."""
    stores = {**STORES, "components": COMPONENTS}
    if kind == BUILT:
        audience = {"audiences": {"invoices": "everyone"}}
        stores = {
            **stores,
            "components": [*COMPONENTS, "realtime"],
            "realtime": audience,
        }
    mode = "embedded" if kind == EMBEDDED else "standalone"
    people = {**NOBODY, "groupRoles": [ADMITS]}
    declared = {"stores": stores, "realtime": REALTIME}
    archive, directory, approval = build(host.path, None, people, declared, ROLES, mode)
    deployment = load(directory, archive, approval)
    store = DurableStore()
    given = Broker(Anyone())
    if kind == BUILT:  # approved as the host will build it
        bindings = DatabricksBindings(store)
        asking = with_realtime(bindings, deployment, family(), set())
    else:
        bindings = asking = DatabricksBindings(
            store, realtime=RealtimeBindingConfig(given)
        )
    assert asking is not None
    monkeypatch.setattr(_serving, "stage", staged(host.path))
    await ask_and_approve(deployment, asking, store)
    app = application(host, kind, bindings, deployment)
    port = free_port()
    async with (
        serving(app, port),
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as client,
    ):
        if kind == BUILT:
            given = app.state.started.live.realtime.broker
        yield given, client


@pytest.fixture
def host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> Host:
    found = Host(tmp_path, pg_server, new_database(True))
    for module in (standalone, embedded):
        monkeypatch.setattr(
            module,
            "DatabricksIdentities",
            partial(DatabricksIdentities, clock=lambda: found.now),
        )
    return found


async def keepalives(reader: Reader, count: int) -> None:
    """Read on until `count` more keepalives have come."""
    wanted = reader.seen.count(b": keepalive") + count

    async def more() -> None:
        while reader.seen.count(b": keepalive") < wanted:
            reader.seen += await anext(reader._chunks)

    await asyncio.wait_for(more(), 3)


@pytest.mark.integration
@pytest.mark.parametrize("kind", [OPERATOR, BUILT, EMBEDDED])
@pytest.mark.parametrize("ending", ["left the group", "token gone"])
async def test_a_channel_of_somebody_a_group_admitted_ends_when_they_leave(
    host: Host, monkeypatch: pytest.MonkeyPatch, ending: str, kind: str
) -> None:
    """On the host's broker, `everyone` counts the people a group admitted, so she
    subscribes at all; on each host and broker her stream ends at the next recheck."""
    async with (
        served(host, monkeypatch, kind) as (broker, client),
        client.stream(
            "GET", "/api/realtime/invoices", headers=headers(**ANA)
        ) as response,
    ):
        assert response.status_code == 200
        reader = Reader(response)
        await reader.until(b": open\n\n")
        for _ in range(2):  # still in the group: the channel goes on past two windows
            host.now += WINDOW
            await keepalives(reader, 2)
        broker.publish(broker.spec("invoices"), {"id": "still"}, None)
        await asyncio.wait_for(reader.until(b"still"), 3)
        if ending == "left the group":
            host.join("11", "ana@example.org", OTHER)
            host.now += WINDOW
        else:
            host.now += _serving.Limits().token_seconds + WINDOW
        await asyncio.wait_for(reader.rest(), 3)
        await eventually(lambda: broker.count() == 0)
        if ending == "left the group":  # a new request is refused at the gate
            again = await client.get("/api/realtime/invoices", headers=headers(**ANA))
            assert (again.status_code, again.json()) == (403, UNIFORM)
    outcomes = [s for _, s, _ in host.rows("realtime:subscribe:invoices")]
    assert outcomes == ["ok", "revoked"]
    reasons = [s for _, s, _ in host.rows("identity:refused")]
    expected = "no_admitting_group" if ending == "left the group" else "unverified"
    assert reasons and reasons[0] == expected
    assert len(host.rows("identity:admitted")) >= 3  # one for each read of `Me`


@pytest.mark.integration
async def test_nobody_subscribes_unless_a_group_the_operator_marked_admits_them(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.join("11", "ana@example.org", OTHER)
    async with served(host, monkeypatch) as (broker, client):
        refused = await client.get("/api/realtime/invoices", headers=headers(**ANA))
        assert (refused.status_code, refused.json()) == (403, UNIFORM)
        assert broker.count() == 0
        host.join("11", "ana@example.org", OTHER, GROUP)
        host.now += WINDOW
        async with client.stream(
            "GET", "/api/realtime/invoices", headers=headers(**ANA)
        ) as joined:
            assert joined.status_code == 200
            await Reader(joined).until(b": open\n\n")
    assert [s for _, s, _ in host.rows("identity:refused")] == ["no_admitting_group"]
    assert [s for _, s, _ in host.rows("realtime:subscribe:invoices")] == ["ok"]


def unused() -> Observations:
    raise AssertionError("nothing is audited before the person is admitted")


def test_the_route_refuses_a_person_no_longer_admitted_with_the_uniform_answer() -> (
    None
):
    """The gate let the request in, and by the time the route asks the person has gone."""
    broker, asked = Broker(Anyone()), []

    async def admitted(actor: Actor) -> bool:
        asked.append(actor.subject)
        return False

    class Signed(BaseHTTPMiddleware):
        async def dispatch(
            self, request: Request, call_next: RequestResponseEndpoint
        ) -> Response:
            request.state.actor = Actor("user:ana@example.org", session="11@456")
            return await call_next(request)

    route = realtime_route(broker, KEEPALIVE, unused, admitted=admitted)
    app = Starlette(routes=[route])
    app.add_middleware(Signed)
    reply = TestClient(app).get("/api/realtime/invoices")
    assert (reply.status_code, reply.json()) == (403, UNIFORM)
    assert reply.headers["cache-control"] == "no-store"
    assert asked == ["user:ana@example.org"] and broker.count() == 0


async def test_everyone_on_the_host_broker_counts_the_people_a_group_admitted(
    tmp_path: Path,
) -> None:
    """The host passes its view of the roster and of the people a group admitted."""
    deployment = capabilities_deploy(
        tmp_path,
        {
            "realtime": REALTIME,
            "stores": stores(realtime={"audiences": {"invoices": "everyone"}}),
        },
    )
    guest = "user:ana@example.org"
    roster = deployment.identities
    for people, allowed in ((roster, False), ({guest}, True), (set(), False)):
        built = with_realtime(DatabricksBindings(), deployment, family(), people)
        assert built is not None and built.realtime is not None
        broker = built.realtime.broker
        broker.admit(parse_realtime(REALTIME["channels"]))
        assert await broker.permitted("invoices", guest) is allowed


__all__ = ["cohort"]
