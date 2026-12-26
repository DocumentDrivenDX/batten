"""Operation endpoints and local sessions over a real Host with fake services."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from batten.asgi import create_app
from batten.capabilities import HostCapabilities, Proceed, with_hooks
from batten.contracts import (
    Actor,
    ArtifactRef,
    ExecutionScope,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.runtime import Host, create_host
from starlette.testclient import TestClient

ORIGIN = "http://127.0.0.1:8820"
ARTIFACT = ArtifactRef("app", "digest")
JSON = {"origin": ORIGIN}
SECOND_KEY = "fedcba9876543210fedcba9876543210"
API_DIGEST = "a" * 64


class Sessions:
    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def resolve(self, cookie: str | None) -> Actor | None:
        subject = self.cookies.get(cookie or "")
        return Actor(subject, cookie) if subject else None

    def login(self, subject: str) -> str | None:
        if subject != "alex":
            return None
        self.cookies["cookie-1"] = subject
        return "cookie-1"

    def logout(self, cookie: str | None) -> None:
        self.cookies.pop(cookie or "", None)

    def profile(self, actor: Actor) -> dict[str, object]:
        return {"id": actor.subject, "name": "Alex"}


class Allow:
    async def check(self, actor: Actor, operation: str) -> bool:
        return True


class Quiet:
    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        return None


class Echo:
    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        result: dict[str, object] = {
            "operation": call.operation,
            "inputs": dict(call.inputs),
        }
        if call.confirmation is not None:
            result["confirmed"] = call.confirmation == "yes"
        if call.scope is not None:
            result["apiDigest"] = call.scope.api_digest
        return OperationOutcome("succeeded", "x", result)

    async def aclose(self) -> None:
        return None


def application_client(
    tmp_path: Path, *, api_digest: str | None = None, max_body_bytes: int = 96
) -> TestClient:
    (tmp_path / "index.html").write_text("<h1>app</h1>")
    host = create_host(
        HostConfig(ARTIFACT, (Operation("echo", False),), 2, 1.0),
        HostServices(Allow(), Quiet(), Echo(), "owned"),
    )
    app = create_app(
        host,
        Sessions(),
        tmp_path,
        origin=ORIGIN,
        max_body_bytes=max_body_bytes,
        api_digest=api_digest,
    )
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 1))


@pytest.fixture
def http(tmp_path: Path) -> TestClient:
    return application_client(tmp_path)


def login(http: TestClient) -> None:
    assert (
        http.post(
            "/api/local-session", json={"actor": "alex"}, headers=JSON
        ).status_code
        == 200
    )


def test_over_nested_json_is_an_invalid_request(tmp_path: Path) -> None:
    http = application_client(tmp_path, max_body_bytes=16384)
    nested = "[" * 1500 + "]" * 1500
    headers = {**JSON, "content-type": "application/json"}
    refused = http.post(
        "/api/local-session", content=f'{{"actor": {nested}}}', headers=headers
    )
    assert refused.status_code == 400
    login(http)
    refused = http.post(
        "/api/operations/echo", content=f'{{"inputs": {nested}}}', headers=headers
    )
    assert (refused.status_code, refused.json()) == (400, {"status": "invalid"})


def test_create_app_requires_a_loopback_origin_and_a_body_bound(tmp_path: Path) -> None:
    host = create_host(
        HostConfig(ARTIFACT, (), 1, 1.0), HostServices(Allow(), Quiet(), Echo())
    )
    with pytest.raises(ValueError):
        create_app(
            host, Sessions(), tmp_path, origin="http://example.com", max_body_bytes=1
        )
    with pytest.raises(ValueError):
        create_app(host, Sessions(), tmp_path, origin=ORIGIN, max_body_bytes=0)


def test_login_session_and_logout(http: TestClient) -> None:
    with http:
        assert http.get("/").text == "<h1>app</h1>"
        assert http.get("/api/session").json() == {"actor": None}
        denied = http.post(
            "/api/local-session", json={"actor": "mallory"}, headers=JSON
        )
        assert denied.status_code == 403
        login(http)
        assert http.get("/api/session").json()["actor"] == {
            "id": "alex",
            "name": "Alex",
        }
        assert http.post("/api/logout", headers=JSON).status_code == 200
        assert http.get("/api/session").json() == {"actor": None}


def test_operations_require_a_session(http: TestClient) -> None:
    with http:
        outcome = http.post("/api/operations/echo", json={"inputs": {}}, headers=JSON)
        assert (outcome.status_code, outcome.json()["code"]) == (403, "denied")


def test_operation_runs_through_the_host(http: TestClient) -> None:
    with http:
        login(http)
        body = {"inputs": {"n": 1}, "key": SECOND_KEY}
        outcome = http.post("/api/operations/echo", json=body, headers=JSON)
        assert outcome.status_code == 200
        assert outcome.json()["status"] == "succeeded"
        assert outcome.json()["invocation"] == SECOND_KEY
        assert outcome.json()["result"] == {"operation": "echo", "inputs": {"n": 1}}
        unknown = http.post("/api/operations/other", json={"inputs": {}}, headers=JSON)
        assert (unknown.status_code, unknown.json()["code"]) == (403, "not_admitted")


@pytest.mark.parametrize(
    "payload",
    [
        {"inputs": "text"},
        {"nothing": 1},
        {"inputs": {}, "extra": 1},
        {"inputs": {}, "key": 5},
        {"inputs": {}, "phase": "other"},
        {"inputs": {}, "confirmation": None},
        {"inputs": {}, "confirmation": ""},
        {"inputs": {}, "phase": "observe", "confirmation": "yes"},
    ],
)
def test_malformed_operation_requests_are_invalid(
    http: TestClient, payload: dict[str, object]
) -> None:
    with http:
        login(http)
        outcome = http.post("/api/operations/echo", json=payload, headers=JSON)
        assert outcome.status_code == 400


def test_oversized_and_non_json_bodies_are_rejected(http: TestClient) -> None:
    with http:
        login(http)
        big = {"inputs": {"text": "x" * 200}}
        assert (
            http.post("/api/operations/echo", json=big, headers=JSON).status_code == 400
        )
        text = http.post("/api/operations/echo", content="{}", headers=JSON)
        assert text.status_code == 400
        array = http.post("/api/operations/echo", json=[1], headers=JSON)
        assert array.status_code == 400


def test_prepared_operation_pin_and_confirmation(tmp_path: Path) -> None:
    with application_client(tmp_path, api_digest=API_DIGEST) as http:
        login(http)
        route = "/api/operations/echo"
        body = {"inputs": {}, "confirmation": "yes"}
        for supplied in (
            [],
            [("x-lintel-api", "0" * 64)],
            [("x-lintel-api", API_DIGEST)] * 2,
        ):
            refused = http.post(
                route, json=body, headers=[("origin", ORIGIN), *supplied]
            )
            assert (refused.status_code, refused.json()) == (
                412,
                {"status": "precondition_failed"},
            )
        for _ in range(3):
            admitted = http.post(
                route, json=body, headers={**JSON, "x-lintel-api": API_DIGEST}
            )
            assert admitted.status_code == 200
            assert admitted.json()["result"] == {
                "operation": "echo",
                "inputs": {},
                "confirmed": True,
                "apiDigest": API_DIGEST,
            }


class Gate:
    def __init__(self) -> None:
        self.host: Host | None = None

    def scope_active(self, scope: ExecutionScope) -> bool:
        return self.host is not None and self.host.scope_active(scope)


def hooked(tmp_path: Path, *, scoped: bool) -> tuple[TestClient, list[bool]]:
    """An app whose `echo` operation has a hook; the hook records whether it had a scope."""
    (tmp_path / "index.html").write_text("<h1>app</h1>")
    seen: list[bool] = []

    async def hook(
        call: OperationCall, context: object, proceed: Proceed
    ) -> OperationOutcome:
        seen.append(call.scope is not None)
        return await proceed()

    gate = Gate()
    capabilities = HostCapabilities(gate, Quiet(), {})
    host = create_host(
        HostConfig(ARTIFACT, (Operation("echo", False),), 2, 1.0),
        HostServices(
            Allow(), Quiet(), with_hooks(Echo(), {"echo": hook}, capabilities), "owned"
        ),
    )
    gate.host = host
    app = create_app(
        host, Sessions(), tmp_path, origin=ORIGIN, max_body_bytes=64, scoped=scoped
    )
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 1)), seen


def test_a_hooked_operation_runs_over_http_when_the_app_is_scoped(
    tmp_path: Path,
) -> None:
    http, seen = hooked(tmp_path, scoped=True)
    with http:
        login(http)
        outcome = http.post("/api/operations/echo", json={"inputs": {}}, headers=JSON)
        assert outcome.status_code == 200 and outcome.json()["status"] == "succeeded"
        assert seen == [True]


def test_a_hooked_operation_is_refused_over_http_without_a_scope(
    tmp_path: Path,
) -> None:
    http, seen = hooked(tmp_path, scoped=False)
    with http:
        login(http)
        outcome = http.post("/api/operations/echo", json={"inputs": {}}, headers=JSON)
        assert (outcome.status_code, outcome.json()["code"]) == (403, "no_scope")
        assert seen == []


@pytest.mark.parametrize(
    "headers", [{}, {"origin": "https://elsewhere.example.test"}, JSON]
)
def test_the_local_host_answers_options_itself_on_every_path(
    http: TestClient, headers: dict[str, str]
) -> None:
    with http:
        login(http)
        for path in ("/", "/api/session", "/api/operations/echo", "/nowhere"):
            found = http.options(path, headers=headers)
            assert (found.status_code, found.content) == (204, b""), path


def test_the_local_host_answers_a_listed_preflight_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = "https://reader.example.test"
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", listed)
    asked = {"origin": listed, "access-control-request-method": "GET"}
    with application_client(tmp_path) as http:
        for path in ("/", "/api/session", "/api/operations/echo", "/nowhere"):
            found = http.options(path, headers=asked)
            assert (found.status_code, found.content) == (204, b""), path
            assert found.headers["access-control-allow-origin"] == listed
            assert "access-control-allow-credentials" not in found.headers
        other = http.options("/", headers={**asked, "origin": "https://x.example.test"})
        assert "access-control-allow-origin" not in other.headers


@pytest.mark.parametrize("bad", ["*", "null", "http://reader.example.test", ""])
def test_a_bad_cors_setting_stops_the_local_host_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", bad)
    with pytest.raises(ValueError, match="exact https origins"):
        application_client(tmp_path)
