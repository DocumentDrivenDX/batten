from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks.identity import DatabricksPersonIdentities
from batten.hosting.databricks.prepared import create_app
from batten.runtime import create_host
from starlette.testclient import TestClient

ORIGIN = "https://app.example.test"
USERNAME = "person@example.test"
API = "a" * 64


class Probe:
    def __init__(self) -> None:
        self.calls: list[OperationCall] = []
        self.captured: list[str] = []

    async def prepare(self) -> None:
        pass

    async def aclose(self) -> None:
        pass

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.captured.append(operation)

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        return OperationOutcome("succeeded", "", {})


async def verify(token: str) -> tuple[str, str] | None:
    return ("91", USERNAME) if token == "fixture-token" else None


def test_apps_dispatches_only_the_verified_scoped_operation() -> None:
    auth = DatabricksPersonIdentities(
        {f"user:{USERNAME}": {"id": "91@42", "email": USERNAME, "roles": ["writer"]}},
        {"save": frozenset({"writer"})},
        verify,
        platform=APPS_PLATFORM,
    )
    probe = Probe()
    host = create_host(
        HostConfig(ArtifactRef("app", "model"), (Operation("save", True),), 1, 1.0),
        HostServices(auth, probe, probe, "owned"),
    )
    app = create_app(host, auth, origin=ORIGIN, api_digest=API, max_body_bytes=128)
    headers = {
        "x-forwarded-host": "app.example.test",
        "x-forwarded-email": USERNAME,
        "x-forwarded-user": "91@42",
        "x-forwarded-access-token": "fixture-token",
        "origin": ORIGIN,
        "x-lintel-api": API,
    }
    path = "/api/operations/save"
    body = {
        "inputs": {},
        "key": "1234567890abcdef1234567890abcdef",
        "confirmation": "yes",
    }
    with TestClient(app, base_url=ORIGIN) as client:
        assert (
            client.post(
                path, json=body, headers={**headers, "x-forwarded-access-token": "bad"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                path, json=body, headers={**headers, "x-lintel-api": "wrong"}
            ).status_code
            == 412
        )
        assert (
            client.post(
                path, json=body, headers={**headers, "origin": "https://other.test"}
            ).status_code
            == 403
        )
        assert not probe.calls
        assert client.post(path, json=body, headers=headers).status_code == 200
        assert client.post(path, json=body, headers=headers).status_code == 200
    assert len(probe.calls) == 2
    for call in probe.calls:
        assert call.actor == Actor(f"user:{USERNAME}", "91@42")
        assert call.scope is not None and call.scope.api_digest == API
        assert call.confirmation == "yes"
        assert not host.scope_active(call.scope)


def test_the_prepared_host_answers_options_before_the_gate() -> None:
    auth = DatabricksPersonIdentities(
        {f"user:{USERNAME}": {"id": "91@42", "email": USERNAME, "roles": ["writer"]}},
        {"save": frozenset({"writer"})},
        verify,
        platform=APPS_PLATFORM,
    )
    probe = Probe()
    host = create_host(
        HostConfig(ArtifactRef("app", "model"), (Operation("save", True),), 1, 1.0),
        HostServices(auth, probe, probe, "owned"),
    )
    app = create_app(host, auth, origin=ORIGIN, api_digest=API, max_body_bytes=128)
    signed_in = {
        "x-forwarded-host": "app.example.test",
        "x-forwarded-email": USERNAME,
        "x-forwarded-user": "91@42",
        "x-forwarded-access-token": "fixture-token",
        "origin": ORIGIN,
    }
    with TestClient(app, base_url=ORIGIN) as client:
        for headers in ({}, signed_in):
            for path in ("/api/operations/save", "/nowhere"):
                found = client.options(path, headers=headers)
                assert (found.status_code, found.content) == (204, b""), path
    assert probe.calls == []
    assert probe.captured == ["ingress:options"]


def test_the_prepared_host_answers_a_listed_preflight_before_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = "https://reader.example.test"
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", listed)
    auth = DatabricksPersonIdentities(
        {f"user:{USERNAME}": {"id": "91@42", "email": USERNAME, "roles": ["writer"]}},
        {"save": frozenset({"writer"})},
        verify,
        platform=APPS_PLATFORM,
    )
    probe = Probe()
    host = create_host(
        HostConfig(ArtifactRef("app", "model"), (Operation("save", True),), 1, 1.0),
        HostServices(auth, probe, probe, "owned"),
    )
    app = create_app(host, auth, origin=ORIGIN, api_digest=API, max_body_bytes=128)
    asked = {"origin": listed, "access-control-request-method": "GET"}
    with TestClient(app, base_url=ORIGIN) as client:
        for path in ("/api/operations/save", "/nowhere"):
            found = client.options(path, headers=asked)
            assert (found.status_code, found.content) == (204, b""), path
            assert found.headers["access-control-allow-origin"] == listed
            assert "access-control-allow-credentials" not in found.headers
    assert probe.calls == []


def test_a_bad_cors_setting_stops_the_prepared_host_at_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", "*")
    auth = DatabricksPersonIdentities({}, {}, verify, platform=APPS_PLATFORM)
    probe = Probe()
    host = create_host(
        HostConfig(ArtifactRef("app", "model"), (Operation("save", True),), 1, 1.0),
        HostServices(auth, probe, probe, "owned"),
    )
    with pytest.raises(ValueError, match="exact https origins"):
        create_app(host, auth, origin=ORIGIN, api_digest=API, max_body_bytes=128)
