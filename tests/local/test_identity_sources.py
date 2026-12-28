from __future__ import annotations

import inspect
import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from batten.asgi import LocalIdentities
from batten.contracts import Actor
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._apps_headers import AppsHeaders, apps_token
from batten.hosting.databricks._deployment import EMBEDDED, Deployment, load
from batten.hosting.databricks._gate import RequestGate
from batten.hosting.databricks._platforms import (
    APPS_PLATFORM,
    Platform,
    host_header,
    platform_named,
    process_platform,
    start_as,
)
from batten.hosting.databricks.apps import launch, run
from batten.hosting.databricks.embedded import EmbeddedHost, Readiness, _Front
from batten.hosting.databricks.identity import (
    DatabricksIdentities,
    DatabricksPersonIdentities,
)
from batten.hosting.local._cookie import CookieSource
from batten.hosting.sources import SignedIn
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route
from starlette.testclient import TestClient
from test_databricks_jobs_deployment import build, identities

PEOPLE = {"alex": {"name": "Alex"}}
ROSTER: dict[str, dict[str, object]] = {
    "user:person@example.org": {
        "id": "123@456",
        "email": "person@example.org",
        "roles": ["member"],
    },
    "user:other@example.org": {
        "id": "999@456",
        "email": "other@example.org",
        "roles": ["member"],
    },
}
ORIGIN = "https://app.example.org"
HOST = "app.example.org"
EMAIL = ("x-forwarded-email", "person@example.org")
USER = ("x-forwarded-user", "123@456")


def request(*pairs: tuple[str, str]) -> Request:
    headers = [(k.encode(), v.encode()) for k, v in pairs]
    return Request({"type": "http", "headers": headers})


class FakeSource:
    sign_in: str | None = "/_batten/sign-in/start"

    def __init__(self) -> None:
        self.sessions: dict[str, SignedIn] = {}
        self.alive: set[str] = set()
        self.is_ready = True

    def add(self, session: str, email: str, subject: str) -> None:
        self.sessions[session] = SignedIn("fake.issuer", subject, session, None, email)
        self.alive.add(session)

    async def identify(self, request: Request) -> SignedIn | str:
        session = request.headers.get("x-fake-session")
        if session is None:
            return "no_fake_session"
        found = self.sessions.get(session)
        return "invalid_fake_session" if found is None else found

    async def still_signed_in(self, session: str) -> bool:
        return session in self.alive

    def routes(self) -> Sequence[BaseRoute]:
        async def start(_req: Request) -> Response:
            return JSONResponse({"step": "start"})

        return (Route("/_batten/sign-in/start", start),)

    def ready(self) -> bool:
        return self.is_ready


class FakeOwner:
    def __init__(self, source: FakeSource) -> None:
        self._source = source
        self.serving = False
        self.is_host_ready = True

    def alive(self, scope: dict[str, Any]) -> bool:
        return scope["path"] == "/healthz" and scope["method"] in {"GET", "HEAD"}

    async def readiness(self) -> Readiness:
        ok = self.serving and self.is_host_ready and self._source.ready()
        return Readiness(
            ok, "running" if ok else "closed", "ready", "none", "none", "fake"
        )


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


@pytest.fixture
def deployment(tmp_path: Path) -> Deployment:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    return load(directory, archive, approval)


@pytest.mark.parametrize(
    ("pairs", "reason"),
    [
        ((), "absent"),
        ((EMAIL, EMAIL, USER), "ambiguous"),
        ((EMAIL,), "ambiguous"),
        ((("x-forwarded-email", "person@example.org\x01"), USER), "malformed"),
        ((("x-forwarded-email", "a" * 300), USER), "malformed"),
    ],
)
async def test_the_apps_source_gives_the_reasons_it_gave_before(
    pairs: tuple[tuple[str, str], ...], reason: str
) -> None:
    assert await AppsHeaders().identify(request(*pairs)) == reason


async def test_the_apps_source_says_who_the_platform_vouches_for() -> None:
    found = await AppsHeaders().identify(request(EMAIL, USER, ("x-other", "1")))
    assert found == SignedIn(
        "databricks.apps", "123@456", "123@456", None, "person@example.org"
    )
    assert await AppsHeaders().still_signed_in("123@456")
    assert AppsHeaders().ready() and AppsHeaders().sign_in is None
    assert list(AppsHeaders().routes()) == []


def test_the_forwarded_token_is_not_carried_by_the_source() -> None:
    assert "token" not in SignedIn.__dataclass_fields__
    assert apps_token(request(("x-forwarded-access-token", "tok"))) == "tok"
    assert apps_token(request()) is None


async def test_the_host_maps_a_signed_in_person_to_an_actor_or_a_reason(
    deployment: Deployment,
) -> None:
    identity = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    found = await identity.identify(request(EMAIL, USER))
    assert isinstance(found, Actor)
    assert (found.subject, found.session) == ("user:person@example.org", "123@456")
    cases = {
        "unknown": (("x-forwarded-email", "stranger@example.org"), USER),
        "mismatch": (EMAIL, ("x-forwarded-user", "987@456")),
        "absent": (),
    }
    for reason, pairs in cases.items():
        assert await identity.identify(request(*pairs)) == reason


def test_the_entry_point_names_the_platform_and_the_deployment_must_agree(
    deployment: Deployment,
) -> None:
    DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    other = replace(APPS_PLATFORM, name="container")
    with pytest.raises(ValueError, match="another host platform"):
        DatabricksIdentities(deployment, platform=other)
    with pytest.raises(ValueError, match="unsupported host platform"):
        platform_named("unknown")


def test_a_host_document_without_a_platform_is_refused(tmp_path: Path) -> None:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    assert load(directory, archive, approval).platform == "apps"
    host = directory / "host.umf.json"
    document = json.loads(host.read_text())
    document["extensions"]["batten.host"].pop("platform")
    host.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        load(directory, archive, approval)


async def test_the_local_source_resolves_the_fixture_people() -> None:
    people = LocalIdentities(PEOPLE, max_sessions=4, ttl_seconds=60)
    source = CookieSource(people)
    cookie = people.login("alex")
    assert cookie is not None
    signed = request(("cookie", f"batten_local={cookie}"))
    found = await source.identify(signed)
    assert found == SignedIn("batten.local", "alex", cookie)
    assert source.actor(signed) == people.resolve(cookie)
    assert await source.still_signed_in(cookie)
    assert source.ready() and source.sign_in is None
    assert await source.identify(request()) == "no_session"
    assert (
        await source.identify(request(("cookie", "batten_local=nope"))) == "no_session"
    )
    people.logout(cookie)
    assert not await source.still_signed_in(cookie)
    assert source.actor(signed) is None


async def test_a_fake_source_refuses_forwarded_headers_and_strips_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = FakeSource()
    source.add("123@456", "person@example.org", "123@456")
    platform = Platform("fake", host_header, lambda: source)
    person_ids = DatabricksPersonIdentities(dict(ROSTER), {}, platform=platform)
    seen: list[dict[str, Any]] = []
    reasons: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        req = Request(scope, receive)
        actor = req.state.actor
        seen.append({
            "actor": actor.subject,
            "session": actor.session,
            "headers": [k for k, _ in scope["headers"]],
            "token": person_ids.vault.token_for(actor),
        })
        await JSONResponse({"actor": actor.subject})(scope, receive, send)

    gate = RequestGate(app, person_ids, HOST, ORIGIN, lambda: None, {})

    async def record_note(reason: str) -> None:
        reasons.append(reason)

    monkeypatch.setattr(gate, "note", record_note)
    client = TestClient(gate, base_url=ORIGIN)
    forged = {
        "host": HOST,
        "x-forwarded-email": "other@example.org",
        "x-forwarded-user": "999@456",
        "x-forwarded-host": HOST,
        "x-forwarded-access-token": "forged-token",
    }
    denied = client.get("/", headers=forged)
    assert denied.status_code == 403
    assert reasons == ["no_fake_session"]
    assert seen == []

    allowed = client.get("/", headers={**forged, "x-fake-session": "123@456"})
    assert allowed.status_code == 200
    assert allowed.json() == {"actor": "user:person@example.org"}
    assert seen[0]["actor"] == "user:person@example.org"
    assert seen[0]["session"] == "123@456"
    assert seen[0]["token"] is None
    assert not any(name.startswith(b"x-forwarded-") for name in seen[0]["headers"])

    wrong_host = client.get(
        "/",
        headers={
            "host": "evil.example.org",
            "x-forwarded-host": HOST,
            "x-fake-session": "123@456",
        },
    )
    assert wrong_host.status_code == 403
    assert reasons[-1] == "host"

    actor = Actor("user:person@example.org", session="123@456")
    assert await person_ids.still_admitted(actor)
    source.alive.discard("123@456")
    assert not await person_ids.still_admitted(actor)


def test_front_serves_readyz_and_sign_in_routes_ahead_of_the_gate() -> None:
    source = FakeSource()
    platform = Platform("fake", host_header, lambda: source)
    person_ids = DatabricksPersonIdentities(dict(ROSTER), {}, platform=platform)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        await JSONResponse({"ok": True})(scope, receive, send)

    gate = RequestGate(app, person_ids, HOST, ORIGIN, lambda: None, {})
    owner = FakeOwner(source)
    front = _Front(app, cast(EmbeddedHost, owner), gate, source.routes())
    client = TestClient(front, base_url=ORIGIN)

    closed = client.get("/readyz")
    assert (closed.status_code, closed.json()) == (503, {"ready": False})
    owner.serving = True
    ready = client.get("/readyz")
    assert (ready.status_code, ready.json()) == (200, {"ready": True})
    assert client.post("/readyz").status_code == 403

    sign_in = client.get("/_batten/sign-in/start")
    assert (sign_in.status_code, sign_in.json()) == (200, {"step": "start"})

    source.is_ready = False
    not_ready = client.get("/readyz")
    assert (not_ready.status_code, not_ready.json()) == (503, {"ready": False})


def test_a_process_names_its_platform_once_and_has_no_default() -> None:
    with pytest.raises(ValueError, match="no launcher"):
        process_platform()
    start_as(APPS_PLATFORM)
    assert process_platform() is APPS_PLATFORM
    with pytest.raises(ValueError, match="already set"):
        start_as(replace(APPS_PLATFORM, name="container"))


def test_the_apps_launcher_runs_a_script_and_a_module_as_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit):
        launch([])
    script = tmp_path / "entry.py"
    script.write_text(
        "import sys\nfrom batten.hosting.databricks._platforms import process_platform\n"
        "assert __name__ == '__main__' and sys.argv[1:] == ['x']\n"
        "assert process_platform().name == 'apps'\n"
        "open(sys.argv[1] + '.done', 'w').close()\n"
    )
    module = tmp_path / "entry_mod.py"
    module.write_text(
        "from batten.hosting.databricks._platforms import process_platform\n"
        "assert __name__ == '__main__'\n"
        "assert process_platform().name == 'apps'\n"
        "open('mod.done', 'w').close()\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    launch([str(script), "x"])
    assert (tmp_path / "x.done").exists()
    launch(["entry_mod"])
    assert (tmp_path / "mod.done").exists()
    ran: list[str] = []
    run(lambda: ran.append(process_platform().name))
    assert ran == ["apps"]


def test_no_identity_class_has_a_default_platform() -> None:
    for cls in (DatabricksIdentities, DatabricksPersonIdentities):
        assert inspect.signature(cls).parameters["platform"].default is inspect._empty


def test_an_embedded_host_does_not_start_without_a_launcher() -> None:
    with pytest.raises(ValueError, match="no launcher named the host platform"):
        EmbeddedHost.from_environment(
            Path("missing-bundle"), Path("missing-deployment")
        )


@pytest.mark.parametrize("liveness", ["/readyz", "/readyz/"])
def test_liveness_cannot_use_the_readiness_path(
    deployment: Deployment, tmp_path: Path, liveness: str
) -> None:
    with pytest.raises(ValueError, match="reserved for readiness"):
        EmbeddedHost._create(
            replace(deployment, mode=EMBEDDED),
            "unused",
            origin=ORIGIN,
            audit=tmp_path / "audit",
            verifier=None,
            platform=APPS_PLATFORM,
            liveness=liveness,
        )
