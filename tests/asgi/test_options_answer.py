from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import pytest
from batten.asgi import CorsPolicy, OptionsAnswer
from batten.contracts import Actor, audit_facts
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

LISTED = "https://listed.example.test"
OTHER = "https://other.example.test"


class Log:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, dict[str, Any]]] = []

    def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AbstractAsyncContextManager[None]:
        raise AssertionError("not used")

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        facts = audit_facts()
        assert facts is not None and not mutation
        self.rows.append((actor.subject, operation, status, dict(facts.attributes)))


class Broken(Log):
    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        raise OSError("disk")


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


class Lab:
    def __init__(self, policy: CorsPolicy | None) -> None:
        self.calls: list[str] = []
        self.log: Log | None = Log()
        self.clock = Clock()
        self.started = 0

        async def handler(request: Request) -> Response:
            self.calls.append(f"{request.method} {request.url.path}")
            return PlainTextResponse("secret rows")

        @asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
            yield

        every = ["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"]
        app = Starlette(
            lifespan=lifespan,
            routes=[
                Route("/page", handler, methods=every),
                Route("/{rest:path}", handler, methods=every),
            ],
        )
        self.answer = OptionsAnswer(
            app,
            log=lambda: self.log,
            policy=policy,
            on_start=self.start,
            monotonic=self.clock,
        )

    def start(self) -> None:
        self.started += 1


@pytest.fixture
def lab() -> Lab:
    return Lab(None)


def client(lab: Lab) -> Iterator[TestClient]:
    with TestClient(lab.answer, base_url="https://app.example.test") as found:
        yield found


@pytest.mark.parametrize("path", ["/page", "/nowhere", "/a/b/c", "/"])
def test_an_anonymous_options_is_answered_with_nothing_and_calls_no_handler(
    lab: Lab, path: str
) -> None:
    with TestClient(lab.answer) as anonymous:
        found = anonymous.options(path)
    assert (found.status_code, found.content) == (204, b"")
    assert found.headers["cache-control"] == "no-store"
    assert not {k for k in found.headers if k.startswith("access-control")}
    assert lab.calls == []


def test_a_preflight_gets_no_cors_headers_without_a_declared_policy(lab: Lab) -> None:
    with TestClient(lab.answer) as anonymous:
        found = anonymous.options(
            "/page",
            headers={
                "origin": LISTED,
                "access-control-request-method": "GET",
            },
        )
        read = anonymous.get("/page", headers={"origin": LISTED})
    assert (found.status_code, found.content) == (204, b"")
    assert "access-control-allow-origin" not in found.headers
    assert "access-control-allow-origin" not in read.headers
    assert lab.calls == ["GET /page"]


def test_other_methods_and_scopes_pass_through(lab: Lab) -> None:
    with TestClient(lab.answer) as anonymous:
        assert anonymous.get("/page").text == "secret rows"
        assert anonymous.put("/x").status_code == 200
    assert lab.calls == ["GET /page", "PUT /x"]
    assert lab.started == 1


def test_a_declared_policy_answers_a_listed_preflight_and_still_calls_nothing() -> None:
    lab = Lab(CorsPolicy(frozenset({LISTED})))
    with TestClient(lab.answer) as anonymous:
        found = anonymous.options(
            "/page",
            headers={
                "origin": LISTED,
                "access-control-request-method": "GET",
                "access-control-request-headers": "Content-Type, traceparent",
            },
        )
    assert (found.status_code, found.content) == (204, b"")
    assert found.headers["access-control-allow-origin"] == LISTED
    assert found.headers["access-control-allow-methods"] == "GET, HEAD"
    assert found.headers["access-control-allow-headers"] == "content-type, traceparent"
    assert found.headers["access-control-max-age"] == "600"
    assert found.headers["vary"] == "origin"
    assert "access-control-allow-credentials" not in found.headers
    assert lab.calls == []


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": OTHER, "access-control-request-method": "GET"},
        {"origin": LISTED, "access-control-request-method": "DELETE"},
        {"origin": LISTED, "access-control-request-method": "POST"},
        {
            "origin": LISTED,
            "access-control-request-method": "GET",
            "access-control-request-headers": "authorization",
        },
        {"origin": LISTED},
        {},
    ],
)
def test_a_preflight_outside_the_policy_is_a_plain_204(headers: dict[str, str]) -> None:
    lab = Lab(CorsPolicy(frozenset({LISTED})))
    with TestClient(lab.answer) as anonymous:
        found = anonymous.options("/anything", headers=headers)
    assert (found.status_code, found.content) == (204, b"")
    assert not {k for k in found.headers if k.startswith("access-control")}
    assert lab.calls == []


def test_credentials_and_response_headers_follow_the_declaration() -> None:
    lab = Lab(CorsPolicy(frozenset({LISTED}), credentials=True))
    with TestClient(lab.answer) as anonymous:
        found = anonymous.options(
            "/page",
            headers={"origin": LISTED, "access-control-request-method": "HEAD"},
        )
        listed = anonymous.get("/page", headers={"origin": LISTED})
        other = anonymous.get("/page", headers={"origin": OTHER})
    assert found.headers["access-control-allow-credentials"] == "true"
    assert listed.headers["access-control-allow-origin"] == LISTED
    assert listed.headers["access-control-allow-credentials"] == "true"
    assert listed.headers["vary"] == "origin"
    assert "access-control-allow-origin" not in other.headers
    assert lab.calls == ["GET /page", "GET /page"]


def test_answers_are_counted_in_one_row_for_each_window(lab: Lab) -> None:
    assert lab.log is not None
    with TestClient(lab.answer) as anonymous:
        for _ in range(500):
            anonymous.options("/page")
        assert lab.log.rows == []
        lab.clock.now = 61.0
        anonymous.options("/page")
        anonymous.options("/page")
    assert lab.log.rows == [
        (
            "unauthenticated",
            "ingress:options",
            "answered",
            {"answered": 500, "window_seconds": 61},
        )
    ]


async def test_drain_writes_what_is_held_and_nothing_when_idle(lab: Lab) -> None:
    assert lab.log is not None
    await lab.answer.drain()
    assert lab.log.rows == []
    with TestClient(lab.answer) as anonymous:
        anonymous.options("/page")
        anonymous.options("/page")
    lab.clock.now = 5.0
    await lab.answer.drain()
    await lab.answer.drain()
    assert [row[3] for row in lab.log.rows] == [{"answered": 2, "window_seconds": 5}]


def test_the_count_waits_for_the_log_and_a_failed_write_does_not_fail_a_request(
    lab: Lab,
) -> None:
    log, lab.log = lab.log, None
    with TestClient(lab.answer) as anonymous:
        assert anonymous.options("/page").status_code == 204
        lab.clock.now = 70.0
        assert anonymous.options("/page").status_code == 204
        assert log is not None and log.rows == []
        lab.log = log
        lab.clock.now = 71.0
        anonymous.options("/page")
        lab.clock.now = 200.0
        anonymous.options("/page")
    assert log is not None
    assert [row[3]["answered"] for row in log.rows] == [2, 1]

    lab.log = Broken()
    with TestClient(lab.answer) as anonymous:
        lab.clock.now = 400.0
        assert anonymous.options("/page").status_code == 204


@pytest.mark.parametrize(
    "origins",
    ["", "*", "null", "https://a.test/path", "a.test", "https://a.test, ftp://b.test"],
)
def test_a_policy_names_exact_origins(origins: str) -> None:
    with pytest.raises(ValueError, match="exact origins"):
        CorsPolicy.declared(origins)


def test_a_policy_is_declared_from_text() -> None:
    declared = CorsPolicy.declared(" https://a.test , http://localhost:8080 ", "true")
    assert declared == CorsPolicy(
        frozenset({"https://a.test", "http://localhost:8080"}), credentials=True
    )
    with pytest.raises(ValueError, match="true or false"):
        CorsPolicy.declared("https://a.test", "yes")
