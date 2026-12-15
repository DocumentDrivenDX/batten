"""The Databricks identity provider, with fakes only: grants, the request gate, the token
vault and token verification.

Nothing here ran against a Databricks workspace; `scripts/probes/` holds the probes that do."""

from __future__ import annotations

import json
from collections.abc import MutableMapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from batten.contracts import Actor, Observations
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._environment import verification_from
from batten.hosting.databricks._gate import RequestGate
from batten.hosting.databricks.identity import (
    DatabricksIdentities,
    ForwardedCredentials,
    TokenVault,
    TokenVerifier,
    WorkspaceMe,
)
from batten.hosting.local._grants import action_grants
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_databricks_jobs_deployment import SP, SP_ID, USER, build, identities

HOST = "app.example.cloud.databricks.com"
ORIGIN = f"https://{HOST}"
TOKEN = "tok-fabricated-person"
PERSON = Actor(USER, session="123@456")


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


@pytest.fixture
def deployment(tmp_path: Path) -> Deployment:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    return load(directory, archive, approval)


def with_grants(
    deployment: Deployment, grants: dict[str, frozenset[str] | None]
) -> Deployment:
    return replace(deployment, grants=grants)


def action(identifier: str, authorization: object) -> dict[str, object]:
    return {"id": identifier, "authorization": authorization}


def document(*actions: dict[str, object]) -> dict[str, Any]:
    return {"modules": [{"extensions": {"umf.actions": {"actions": list(actions)}}}]}


def test_grants_come_from_the_roles_each_action_declares() -> None:
    doc = document(
        action("submit", {"kind": "roles", "profile": "p", "roles": ["member"]}),
        action("audit", {"kind": "policy", "profile": "p", "resources": ["r"]}),
        {"id": "bare"},
    )
    assert action_grants(doc) == {
        "submit": frozenset({"member"}),
        "audit": None,
    }
    with pytest.raises(ValueError, match="invalid action authorization"):
        action_grants(document(action("x", {"kind": "roles", "roles": "member"})))


@pytest.mark.parametrize(
    "authorization", [None, {}, "roles", {"kind": "anyone"}, {"kind": "roles"}]
)
def test_an_authorization_umf_does_not_define_refuses_the_release(
    authorization: object,
) -> None:
    with pytest.raises(ValueError, match="invalid action authorization"):
        action_grants(document(action("x", authorization)))


async def test_an_empty_grant_map_allows_only_the_snapshot(
    deployment: Deployment,
) -> None:
    identity = DatabricksIdentities(with_grants(deployment, {}))
    assert await identity.check(PERSON, "snapshot")
    assert not await identity.check(PERSON, "submit")


async def test_a_person_is_allowed_only_the_operations_their_roles_grant(
    deployment: Deployment,
) -> None:
    identity = DatabricksIdentities(
        with_grants(
            deployment,
            {
                "submit": frozenset({"member"}),
                "approve": frozenset({"manager"}),
                "audit": None,
            },
        )
    )
    assert await identity.check(PERSON, "submit")
    assert await identity.check(PERSON, "snapshot")
    assert await identity.check(PERSON, "audit")  # policy: the worker decides
    assert not await identity.check(PERSON, "approve")  # role not held
    assert not await identity.check(PERSON, "undeclared")  # unknown operation refused
    assert not await identity.check(replace(PERSON, session="999@456"), "submit")
    assert not await identity.check(replace(PERSON, session=None), "submit")
    assert not await identity.check(Actor("user:other@example.org", "123@456"), "x")
    assert not await identity.check(replace(PERSON, kind="service"), "submit")


async def test_a_service_principal_is_never_a_person(tmp_path: Path) -> None:
    archive, directory, approval = build(tmp_path, JOBS_PLAN, identities())
    identity = DatabricksIdentities(load(directory, archive, approval))
    as_person = Actor(SP, session=SP_ID)
    assert not await identity.check(as_person, "submit")
    batch = identity.batch_actor()
    assert await identity.check(batch, "submit")
    assert not await identity.check(batch, "snapshot")
    assert await identity.credentials.credential(batch) is None


JOBS_PLAN = {
    "jobs": [{"id": "import", "function": "submit", "timeout_ms": 5000}],
    "schedules": [],
    "prefix": "batten-example",
    "resource": "jobs:workspace/example",
}


def headers(
    email: str | None = "person@example.org",
    user: str | None = "123@456",
    token: str | None = TOKEN,
    host: str | None = HOST,
    origin: str | None = None,
    extra: tuple[tuple[bytes, bytes], ...] = (),
) -> list[tuple[bytes, bytes]]:
    pairs = {
        b"x-forwarded-email": email,
        b"x-forwarded-user": user,
        b"x-forwarded-access-token": token,
        b"x-forwarded-host": host,
        b"origin": origin,
    }
    return [(k, v.encode()) for k, v in pairs.items() if v is not None] + list(extra)


class Log:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str, bool]] = []

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.frames.append((actor.subject, operation, status, mutation))


def app_for(
    identity: DatabricksIdentities, log: Log
) -> tuple[Starlette, list[dict[str, object]]]:
    """A probe app behind the real gate. The probe reports what a handler could see."""
    seen: list[dict[str, object]] = []

    async def probe(request: Request) -> Response:
        actor: Actor = request.state.actor
        seen.append({
            "token_header": "x-forwarded-access-token" in request.headers,
            "credential": await identity.credentials.credential(actor),
            "other": await identity.credentials.credential(Actor("user:x@y.z", "1@2")),
            "batch": await identity.credentials.credential(
                Actor(actor.subject, actor.session, "batch")
            ),
        })
        if request.query_params.get("fail"):
            raise ValueError("handler failed")
        return JSONResponse({"ok": True})

    app = Starlette(routes=[Route("/", probe, methods=["GET", "POST"])])
    app.state.log = log
    app.add_middleware(
        RequestGate,
        identities=identity,
        hostname=HOST,
        origin=ORIGIN,
        log=lambda: cast(Observations, log),
        headers={"cache-control": "no-store"},
    )
    return app, seen


async def call(
    app: Starlette,
    pairs: list[tuple[bytes, bytes]],
    method: str = "GET",
    query: bytes = b"",
) -> tuple[int, bytes]:
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": "/",
            "raw_path": b"/",
            "query_string": query,
            "headers": pairs,
            "server": ("testserver", 443),
            "client": ("203.0.113.9", 1234),
        },
        receive,
        send,
    )
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    return start["status"], body


async def test_the_gate_admits_the_person_and_holds_their_token_for_the_request(
    deployment: Deployment,
) -> None:
    identity, log = DatabricksIdentities(deployment), Log()
    app, seen = app_for(identity, log)
    status, body = await call(app, headers())
    assert status == 200 and TOKEN.encode() not in body
    assert seen == [
        {"token_header": False, "credential": TOKEN, "other": None, "batch": None}
    ]
    # The hold ended with the request.
    assert await identity.credentials.credential(PERSON) is None
    assert log.frames == []


async def test_the_token_is_released_even_when_the_handler_raises(
    deployment: Deployment,
) -> None:
    identity = DatabricksIdentities(deployment)
    app, _ = app_for(identity, Log())
    status, _ = await call(app, headers(), query=b"fail=1")
    assert status == 400
    assert await identity.credentials.credential(PERSON) is None


async def test_every_refusal_is_one_body_and_names_only_its_reason_class(
    deployment: Deployment,
) -> None:
    identity, log = DatabricksIdentities(deployment), Log()
    app, seen = app_for(identity, log)
    cases = {
        "absent": headers(email=None, user=None),
        "ambiguous": headers(extra=((b"x-forwarded-user", b"123@456"),)),
        "malformed": headers(email="person@example.org\x01"),
        "unknown": headers(email="stranger@example.org"),
        "mismatch": headers(user="987@456"),
        "host": headers(host="evil.example.com"),
    }
    bodies = set()
    for reason, pairs in cases.items():
        status, body = await call(app, pairs)
        assert status == 403, reason
        bodies.add(body)
    status, body = await call(app, headers(origin="https://evil.example.com"), "POST")
    assert status == 403
    bodies.add(body)
    assert bodies == {b'{"status":"denied","code":"denied"}'}
    assert [f[2] for f in log.frames] == [*cases, "origin"]
    assert {f[1] for f in log.frames} == {"identity:refused"}
    assert not any(f[3] for f in log.frames)
    dumped = json.dumps(log.frames)
    for secret in (TOKEN, "stranger", "987@456", "evil.example.com", "person@"):
        assert secret not in dumped
    assert seen == []


async def test_a_post_needs_the_exact_origin(deployment: Deployment) -> None:
    app, _ = app_for(DatabricksIdentities(deployment), Log())
    assert (await call(app, headers(origin=ORIGIN), "POST"))[0] == 200
    assert (await call(app, headers(), "POST"))[0] == 403


async def test_a_real_sized_token_is_held_and_an_enormous_one_is_not(
    deployment: Deployment,
) -> None:
    """The proxy forwards a 1,264-byte JWT (dev workspace, 2026-12-09); the 256-byte limit that
    suits the email and user headers once refused every token."""
    app, seen = app_for(DatabricksIdentities(deployment), Log())
    real = "a" * 1264
    assert (await call(app, headers(token=real)))[0] == 200
    assert seen[-1]["credential"] == real
    assert (await call(app, headers(token="a" * 9000)))[0] == 200
    assert seen[-1]["credential"] is None


async def test_a_duplicated_token_header_holds_nothing(deployment: Deployment) -> None:
    identity = DatabricksIdentities(deployment)
    app, seen = app_for(identity, Log())
    pairs = headers(extra=((b"x-forwarded-access-token", b"other"),))
    assert (await call(app, pairs))[0] == 200
    assert seen[0]["credential"] is None


def test_the_vault_hands_the_token_to_one_person_and_expires() -> None:
    now = [100.0]
    vault = TokenVault(ttl_seconds=30.0, clock=lambda: now[0])
    credentials = ForwardedCredentials(vault)
    assert (
        repr(vault) == "TokenVault()" and repr(credentials) == "ForwardedCredentials()"
    )
    with vault.hold(PERSON, TOKEN):
        assert TOKEN not in repr(vault)
        assert vault.token_for(PERSON) == TOKEN
        assert vault.token_for(replace(PERSON, session="9@9")) is None
        assert vault.token_for(replace(PERSON, kind="batch")) is None
        now[0] = 130.0
        assert vault.token_for(PERSON) is None
    now[0] = 100.0
    assert vault.token_for(PERSON) is None
    with vault.hold(PERSON, None):
        assert vault.token_for(PERSON) is None


def verifier(
    known: dict[str, tuple[str, str]], calls: list[str] | None = None
) -> TokenVerifier:
    async def verify(token: str) -> tuple[str, str] | None:
        if calls is not None:
            calls.append(token)
        return known.get(token)

    return verify


async def test_token_verification_refuses_a_token_that_is_not_the_persons(
    deployment: Deployment,
) -> None:
    calls: list[str] = []
    known = {
        TOKEN: ("123", "person@example.org"),
        "tok-other": ("555", "other@example.org"),
        "tok-wrong-id": ("124", "person@example.org"),
    }
    now = [0.0]
    identity = DatabricksIdentities(
        deployment, verifier(known, calls), clock=lambda: now[0]
    )
    log = Log()
    app, seen = app_for(identity, log)
    assert (await call(app, headers()))[0] == 200
    assert (await call(app, headers()))[0] == 200
    assert calls == [TOKEN]  # cached by the token's hash for the cache window
    now[0] = 61.0
    assert (await call(app, headers()))[0] == 200
    assert calls == [TOKEN, TOKEN]
    for token in ("tok-other", "tok-wrong-id", "tok-unknown", None):
        assert (await call(app, headers(token=token)))[0] == 403
    assert [f[2] for f in log.frames] == ["unverified"] * 4
    assert len(seen) == 3
    assert "tok-" not in json.dumps(log.frames)


async def test_token_mode_admits_a_real_sized_token_and_refuses_an_enormous_one(
    deployment: Deployment,
) -> None:
    """Token mode refused every request while the token header shared the 256-byte limit."""
    real = "a" * 1264
    known = {real: ("123", "person@example.org")}
    app, seen = app_for(DatabricksIdentities(deployment, verifier(known)), Log())
    assert (await call(app, headers(token=real)))[0] == 200
    assert seen[-1]["credential"] == real
    assert (await call(app, headers(token="a" * 9000)))[0] == 403


async def test_a_failed_verification_is_not_cached(deployment: Deployment) -> None:
    known: dict[str, tuple[str, str]] = {}
    calls: list[str] = []
    identity = DatabricksIdentities(deployment, verifier(known, calls))
    app, _ = app_for(identity, Log())
    assert (await call(app, headers()))[0] == 403
    known[TOKEN] = ("123", "person@example.org")
    assert (await call(app, headers()))[0] == 200


def test_verification_is_chosen_by_the_operator() -> None:
    host = "https://adb.example.cloud.databricks.com/"
    assert verification_from("headers", host) is None
    assert isinstance(verification_from("token", host), WorkspaceMe)
    with pytest.raises(ValueError, match="headers or token"):
        verification_from("", host)


async def test_the_workspace_verifier_fails_closed() -> None:
    me = WorkspaceMe("unreachable.invalid", timeout=0.2)
    assert await me("tok") is None


async def test_the_workspace_verifier_never_follows_a_redirect() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received: list[str | None] = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            received.append(self.headers.get("authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"id": "123", "userName": "person@example.org"}')

        def log_message(self, format: str, *args: object) -> None:
            return

    target = HTTPServer(("127.0.0.1", 0), Target)

    class Redirect(Target):
        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("location", f"http://127.0.0.1:{target.server_port}/x")
            self.end_headers()

    first = HTTPServer(("127.0.0.1", 0), Redirect)
    for server in (target, first):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        me = WorkspaceMe(f"127.0.0.1:{first.server_port}", scheme="http")
        assert await me("tok") is None
        assert received == []
    finally:
        target.shutdown()
        first.shutdown()
