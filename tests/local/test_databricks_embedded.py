from __future__ import annotations

import base64
import importlib.util
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from _stream import free_port, serving
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._server import DrainingServer
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.permissions import PermissionsError
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.testing import FakeWorkspace, Me, embedded_host
from pgsupport import LOGIN, PgServer, q
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.types import ASGIApp
from starlette.websockets import WebSocketDisconnect
from test_databricks_capabilities import Provider, approve
from test_databricks_jobs_deployment import build, identities
from test_databricks_realtime import ORIGIN, SETTINGS, SIGNED_IN
from test_deny_by_default import ACTIONS
from test_local_realtime import Reader

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
KEY = b"k" * 32
TOKEN = "fabricated-token"
SUBMIT: dict[str, object] = {
    "id": "submit",
    "authorization": {"kind": "policy", "profile": "p", "resources": []},
}
AUDIT = {
    "schema": "batten_store",
    "components": ["audit"],
    "sharesApplicationData": True,
}
REALTIME = {
    **AUDIT,
    "components": ["audit", "permissions", "realtime"],
    "realtime": {"audiences": {"invoices": "everyone", "inbox": "everyone"}},
}
CHANGE = {"inputs": {}, "key": "a" * 32}


def example() -> Any:
    spec = importlib.util.spec_from_file_location(
        "embedded_example", ROOT / "examples/embedded-host/app.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


class Place:
    def __init__(
        self, tmp_path: Path, server: PgServer, database: str, workspace: FakeWorkspace
    ) -> None:
        self.path, self.server, self.database = tmp_path, server, database
        self.workspace = workspace
        self.worker = Provider()

    def host(
        self,
        capabilities: object | None = None,
        actions: tuple[dict[str, object], ...] = (SUBMIT,),
        signed_in: bool = False,
    ) -> EmbeddedHost:
        archive, directory, approval = build(
            self.path,
            None,
            identities(service=False),
            capabilities or {"stores": AUDIT},
            actions,
            "embedded",
        )
        return embedded_host(
            archive,
            directory,
            approval,
            workspace=self.workspace,
            database=self.server.conninfo(LOGIN, self.database),
            origin=ORIGIN,
            audit=self.path / "audit",
            identity="token" if signed_in else "headers",
        )

    def sql(self, statement: str) -> list[tuple[Any, ...]]:
        with psycopg.connect(
            self.server.conninfo("postgres", self.database), autocommit=True
        ) as db:
            found = db.execute(q(statement))
            return found.fetchall() if found.description else []

    def rows(self) -> list[tuple[Any, ...]]:
        return self.sql(
            "SELECT operation, status FROM batten_store.audit_events ORDER BY seq"
        )


@pytest.fixture
def place(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> Generator[Place]:
    monkeypatch.setenv("BATTEN_LEDGER_KEY", base64.urlsafe_b64encode(KEY).decode())
    with FakeWorkspace(people={TOKEN: Me("123", "person@example.org")}) as workspace:
        yield staged(tmp_path, monkeypatch, pg_server, new_database(True), workspace)


def staged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    database: str,
    workspace: FakeWorkspace,
) -> Place:
    found = Place(tmp_path, pg_server, database, workspace)

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Provider, Path]]:
        yield found.worker, Path(mkdtemp(dir=tmp_path))

    monkeypatch.setattr(_serving, "stage", stage)
    return found


def mounted(host: EmbeddedHost) -> ASGIApp:
    return host.front(example().create_app(host))


def client(app: ASGIApp, **headers: str) -> TestClient:
    return TestClient(
        app, base_url=ORIGIN, headers={**SIGNED_IN, "origin": ORIGIN, **headers}
    )


def test_the_application_keeps_its_routes_and_batten_checks_every_one(
    place: Place,
) -> None:
    app = mounted(place.host())
    with client(app) as signed_in:
        home = signed_in.get("/")
        assert home.text.endswith("<p>person@example.org")
        assert "content-security-policy" not in home.headers
        assert signed_in.get("/api/session").json()["actor"]["roles"] == ["member"]
        assert signed_in.get("/api/credentials").json() == {"purposes": {}}
        assert signed_in.post("/api/operations/submit", json=CHANGE).status_code == 200
        assert signed_in.post("/submit").json() == {"status": "succeeded"}
        assert signed_in.post("/api/operations/submit", content=b"{").status_code == 400
        for path in ("/", "/nowhere", "/api/session", "/api/readiness"):
            refused = signed_in.get(
                path, headers={"x-forwarded-email": "stranger@example.org"}
            )
            assert (refused.status_code, refused.json()["code"]) == (403, "denied")
        elsewhere = signed_in.post("/submit", headers={"origin": "https://evil.test"})
        assert elsewhere.status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with signed_in.websocket_connect("/"):
                pytest.fail("a WebSocket was accepted")
    assert [call.operation for call in place.worker.calls] == ["submit", "submit"]
    assert place.worker.calls[1].key
    assert place.rows() == [
        ("submit", "started"),
        ("submit", "succeeded"),
        ("submit", "started"),
        ("submit", "succeeded"),
        *[("identity:refused", "unknown")] * 4,
        ("identity:refused", "origin"),
        ("identity:refused", "websocket"),
    ]


def test_liveness_needs_nobody_and_says_nothing(place: Place) -> None:
    app = mounted(place.host())
    with TestClient(app, base_url=ORIGIN) as nobody:
        alive = nobody.get("/healthz")
        assert (alive.status_code, alive.json()) == (200, {"status": "ok"})
        assert nobody.post("/healthz").status_code == 403
        assert nobody.get("/healthz/").status_code == 403
        assert nobody.get("/api/readiness").status_code == 403


def test_the_probe_needs_nobody_and_says_only_whether_the_host_is_ready(
    place: Place,
) -> None:
    app = mounted(place.host())
    closed = TestClient(app, base_url=ORIGIN).get("/readyz")
    assert (closed.status_code, closed.json()) == (503, {"ready": False})
    with TestClient(app, base_url=ORIGIN) as nobody:
        ready = nobody.get("/readyz")
        assert (ready.status_code, ready.json()) == (200, {"ready": True})
        assert nobody.post("/readyz").status_code == 403
        place.sql("ALTER TABLE batten_store.audit_events RENAME TO elsewhere")
        lost = nobody.get("/readyz")
        assert (lost.status_code, lost.json()) == (503, {"ready": False})
        place.sql("ALTER TABLE batten_store.elsewhere RENAME TO audit_events")
        assert nobody.get("/readyz").status_code == 200


ANY = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def catching(host: EmbeddedHost, seen: list[str]) -> ASGIApp:
    async def everything(request: Request) -> Response:
        seen.append(request.url.path)
        return JSONResponse({"rows": ["private"]})

    app = example().create_app(host)
    app.router.routes.extend([
        Route("/data", everything, methods=ANY),
        Route("/{rest:path}", everything, methods=ANY),
    ])
    return host.front(app)


PATHS = ("/", "/submit", "/data", "/api/session", "/api/operations/submit", "/nowhere")


def test_an_anonymous_options_is_answered_by_the_host_and_reaches_nothing(
    place: Place,
) -> None:
    seen: list[str] = []
    host = place.host()
    with TestClient(catching(host, seen), base_url=ORIGIN) as nobody:
        for path in (*PATHS, "/healthz", "/a/b/c"):
            found = nobody.options(path)
            assert (found.status_code, found.content) == (204, b""), path
        found = nobody.options("/data", headers={"origin": "https://elsewhere.test"})
        assert (found.status_code, found.content) == (204, b"")
        assert "access-control-allow-origin" not in found.headers
        assert nobody.get("/data").status_code == 403
        assert nobody.portal is not None
        nobody.portal.call(host.drain)
    assert seen == []
    assert place.worker.calls == []
    assert place.rows() == [
        ("identity:refused", "absent"),
        ("ingress:options", "answered"),
    ]
    counted = place.sql(
        "SELECT frame->'attributes'->>'answered' FROM batten_store.audit_events"
        " WHERE operation = 'ingress:options'"
    )
    assert counted == [("9",)]


def test_a_signed_in_options_is_answered_the_same_way(place: Place) -> None:
    seen: list[str] = []
    with client(catching(place.host(), seen)) as signed_in:
        for path in PATHS:
            found = signed_in.options(path)
            assert (found.status_code, found.content) == (204, b""), path
    assert seen == []


def test_a_declared_cors_policy_answers_the_preflight_and_still_reaches_nothing(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    listed = "https://reader.example.test"
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", listed)
    host = place.host()
    asked = {"origin": listed, "access-control-request-method": "GET"}
    with TestClient(catching(host, seen), base_url=ORIGIN) as nobody:
        for path in PATHS:
            found = nobody.options(path, headers=asked)
            assert (found.status_code, found.content) == (204, b""), path
            assert found.headers["access-control-allow-origin"] == listed
            assert "access-control-allow-credentials" not in found.headers
        elsewhere = nobody.options(
            "/data", headers={**asked, "origin": "https://x.test"}
        )
        assert "access-control-allow-origin" not in elsewhere.headers
        write = nobody.options(
            "/data", headers={**asked, "access-control-request-method": "POST"}
        )
        assert "access-control-allow-origin" not in write.headers
    assert seen == []
    assert place.worker.calls == []


def test_a_bad_cors_setting_stops_the_embedded_host_at_start(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", "*")
    host = place.host()
    with pytest.raises(ValueError, match="exact https origins"):
        host.front(example().create_app(host))


def test_the_host_does_not_open_unless_the_application_is_served_through_its_front(
    place: Place,
) -> None:
    host = place.host()
    app = example().create_app(host)
    with pytest.raises(RuntimeError, match="front layer"):
        with client(app):
            pytest.fail("the host opened")
    with client(host.front(app)) as signed_in:
        assert signed_in.get("/api/session").status_code == 200


def test_readiness_says_whether_a_call_can_be_recorded(place: Place) -> None:
    app = mounted(place.host())
    with client(app) as signed_in:
        ready = signed_in.get("/api/readiness")
        assert ready.status_code == 200
        assert ready.json() == {
            "ready": True,
            "host": "running",
            "audit": "ready",
            "tables": "none",
            "agent_store": "none",
            "identity": "headers",
        }
        place.sql("ALTER TABLE batten_store.audit_events RENAME TO elsewhere")
        lost = signed_in.get("/api/readiness")
        assert (lost.status_code, lost.json()["audit"]) == (503, "unavailable")
        assert signed_in.post("/submit").json() == {"status": "unavailable"}
        assert place.worker.calls == []
        place.sql("ALTER TABLE batten_store.elsewhere RENAME TO audit_events")
        assert signed_in.get("/api/readiness").status_code == 200


def test_the_record_outlives_a_restart_of_the_same_application(place: Place) -> None:
    app = mounted(place.host())
    for _ in range(2):
        with client(app) as signed_in:
            assert signed_in.post("/submit").status_code == 200
        (place.path / "audit/audit.jsonl").unlink()
    assert place.rows() == [("submit", "started"), ("submit", "succeeded")] * 2


def test_an_action_without_an_authorization_is_refused(place: Place) -> None:
    app = mounted(place.host(actions=ACTIONS))
    with client(app) as signed_in:
        found = {
            name: signed_in.post(
                f"/api/operations/{name}", json={**CHANGE, "key": f"{n}" * 32}
            ).json()["status"]
            for n, name in enumerate(("bare", "roled", "judged", "snapshot"))
        }
    assert found == {
        "bare": "denied",
        "roled": "succeeded",
        "judged": "succeeded",
        "snapshot": "succeeded",
    }
    assert [c.operation for c in place.worker.calls] == ["roled", "judged", "snapshot"]


def test_a_deployment_with_no_grants_serves_only_the_snapshot(place: Place) -> None:
    app = mounted(place.host(actions=({"id": "submit"},)))
    with client(app) as signed_in:
        found = [
            signed_in.post(f"/api/operations/{name}", json=CHANGE).json()["status"]
            for name in ("submit", "snapshot")
        ]
    assert found == ["denied", "succeeded"]


def test_a_forged_header_without_the_persons_token_is_refused(place: Place) -> None:
    app = mounted(place.host(signed_in=True))
    with client(app) as signed_in:
        assert signed_in.get("/").status_code == 403
        token = {"x-forwarded-access-token": TOKEN}
        assert signed_in.get("/", headers=token).status_code == 200
        ready = signed_in.get("/api/readiness", headers=token).json()
        assert ready["identity"] == "token"


def test_the_host_does_not_open_without_its_gate_or_its_tables(place: Place) -> None:
    host = place.host()

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with host.open():
            yield

    with pytest.raises(RuntimeError, match="gate is not installed"):
        with TestClient(Starlette(lifespan=lifespan)):
            pytest.fail("the host opened")
    place.sql("DELETE FROM batten_store.store_migrations WHERE component = 'audit'")
    with pytest.raises(ValueError, match="store migration required: audit"):
        with client(mounted(place.host())):
            pytest.fail("the host opened")


def test_an_application_that_never_opens_the_host_serves_nothing(place: Place) -> None:
    host = place.host()

    async def page(_request: Request) -> Response:
        raise AssertionError("served")

    app = Starlette(routes=[Route("/", page)])
    app.add_middleware(host.gate)
    with client(app) as signed_in:
        assert signed_in.get("/").status_code == 503


def test_the_two_kinds_of_deployment_are_not_interchangeable(place: Place) -> None:
    database = "host=unused"
    embedded = place.host()._serving.deployment
    with pytest.raises(ValueError, match="served by its own application"):
        standalone.create_app(embedded, database, ORIGIN, place.path / "audit")
    with pytest.raises(ValueError, match="not prepared for an embedded host"):
        EmbeddedHost._create(
            replace(embedded, mode="standalone"),
            database,
            origin=ORIGIN,
            audit=place.path / "audit",
            verifier=None,
            platform=APPS_PLATFORM,
        )
    with pytest.raises(ValueError, match="stores binding to list audit"):
        place.host({"stores": {**AUDIT, "components": ["settings"]}})


async def test_capabilities_streams_and_drain(place: Place) -> None:
    host = place.host({**SETTINGS, "stores": REALTIME})

    async def publish(request: Request) -> Response:
        async with host.capabilities(request) as batten:
            channel = batten.realtime().channel("invoices")
            await channel.publish({"id": "inv-1"})
        return JSONResponse({"ok": True})

    app = example().create_app(host)
    app.router.routes.insert(0, Route("/publish", publish, methods=["POST"]))
    app = host.front(app)
    with pytest.raises(PermissionsError, match="permission_pending"):
        with client(app):
            pytest.fail("the host opened")
    source = ConnectionSource(
        SourceSettings(place.server.conninfo(LOGIN, place.database), "batten_store")
    )
    try:
        store = PostgresEventStore(source, keys=LedgerKeys(KEY))
        await approve(store, host._serving.deployment)  # ty: ignore[invalid-argument-type]
    finally:
        await source.aclose()
    port = free_port()
    headers = {**SIGNED_IN, "origin": ORIGIN}
    async with (
        serving(app, port, make=lambda c: DrainingServer(c, host.drain)),
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", headers=headers, timeout=10
        ) as signed_in,
        signed_in.stream("GET", "/api/realtime/invoices") as stream,
    ):
        assert stream.status_code == 200
        reader = Reader(stream)
        await reader.until(b": open")
        assert (await signed_in.post("/publish")).status_code == 200
        await reader.until(b"inv-1")
        await host.drain()
        assert b": closed" in await reader.rest()
        assert (await signed_in.post("/submit")).status_code == 503
        assert (await signed_in.get("/healthz")).status_code == 200
    operations = [operation for operation, _ in place.rows()]
    assert "realtime:publish:invoices" in operations
