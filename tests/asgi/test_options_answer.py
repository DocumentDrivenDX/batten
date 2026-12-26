from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import pytest
from batten.asgi import OptionsAnswer
from batten.contracts import Actor, audit_facts
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient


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
    def __init__(self) -> None:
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
            on_start=self.start,
            monotonic=self.clock,
        )

    def start(self) -> None:
        self.started += 1


@pytest.fixture
def lab() -> Lab:
    return Lab()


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


def test_other_methods_and_scopes_pass_through(lab: Lab) -> None:
    with TestClient(lab.answer) as anonymous:
        assert anonymous.get("/page").text == "secret rows"
        assert anonymous.put("/x").status_code == 200
    assert lab.calls == ["GET /page", "PUT /x"]
    assert lab.started == 1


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


def test_a_preflight_is_answered_like_any_other_options(lab: Lab) -> None:
    with TestClient(lab.answer) as anonymous:
        found = anonymous.options(
            "/page",
            headers={
                "origin": "https://reader.example.test",
                "access-control-request-method": "GET",
                "access-control-request-headers": "content-type",
            },
        )
    assert (found.status_code, found.content) == (204, b"")
    assert not {k for k in found.headers if k.startswith("access-control")}
    assert lab.calls == []
