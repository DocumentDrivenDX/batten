"""The API and GraphQL refuse alike, and an ended session gets no rows."""

import asyncio
import json
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from approval_desk.exposure import API_DIGEST
from starlette.testclient import TestClient
from test_approval_graphql import KEY, ORIGIN, READ, SEED, SUBMIT, Memory, desk

FAILED = "PRECONDITION_FAILED"
EDIT = (
    "mutation Edit($id: ID!, $title: String!, $revision: String!) { editRequest("
    f'id: $id, title: $title, revision: $revision, invocationKey: "{KEY}")'
    " { status } }"
)
COUNT = {"effects": [{"integerToken": "0"}]}
STALE = {"table": {"status": "applied", "durability": "committed", "receipt": COUNT}}


class Desk(Memory):
    answer: Mapping[str, object] | None = None
    http: TestClient
    runtime: Any

    async def execute(self, *args: Any, **kwargs: Any) -> Mapping[str, object]:
        return self.answer or await super().execute(*args, **kwargs)

    def post(self, path: str, body: object) -> Any:
        headers = {"origin": ORIGIN, "x-lintel-api": API_DIGEST}
        headers["content-type"] = "application/json"
        url = "/apps/approval-desk/api/" + path
        return self.http.post(url, content=json.dumps(body), headers=headers)

    def ask(self, query: str, **variables: str) -> Any:
        return self.post("graphql", {"query": query, "variables": variables})


@pytest.fixture
def app(tmp_path: Path) -> Iterator[Desk]:
    app = Desk()
    app.runtime, _ = desk(tmp_path, app)
    with TestClient(
        app.runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)
    ) as app.http:
        cookie = app.runtime.identities.login("alex")
        app.http.cookies.set("batten_local", str(cookie))
        yield app


def _error(code: str) -> dict[str, object]:
    return {"errors": [{"message": code, "extensions": {"code": code}}]}


def _break(app: Desk, cause: str) -> None:
    host, seen = app.runtime.host, []

    async def check(_actor: object, _operation: str) -> bool:
        await asyncio.sleep(5 if cause == "slow" else 0)
        seen.append(cause)
        return cause == "revoked" and len(seen) % 2 == 1

    if cause == "stopping":
        host.admitted = False
    elif cause == "full":
        host.config = replace(host.config, max_concurrency=0)
    else:
        app.runtime.identities.check = check
    if cause == "slow":
        host.config = replace(host.config, timeout_seconds=0.05)


@pytest.mark.parametrize(
    ("cause", "status", "code", "name"),
    [
        ("forbidden", "denied", "denied", "DENIED"),
        ("DENIED", "denied", "DENIED", "DENIED"),
        ("revoked", "denied", "authority_revoked", "DENIED"),
        ("stopping", "denied", "not_admitted", "API_MISMATCH"),
        ("\u0001", "invalid", "invalid", "INVALID"),
        ("INVALID", "invalid", "INVALID", "INVALID"),
        ("\ud800", "invalid", "invalid_inputs", "INVALID"),
        ("STALE", "precondition_failed", "stale_or_denied", FAILED),
        (FAILED, "precondition_failed", FAILED, FAILED),
        ("CONFLICT", "precondition_failed", "CONFLICT", "CONFLICT"),
        ("full", "unavailable", "limit_exceeded", "LIMIT_EXCEEDED"),
        ("slow", "unavailable", "deadline_exceeded", "LIMIT_EXCEEDED"),
        ("OTHER", "unavailable", "provider_unavailable", "BUSY"),
    ],
)
def test_each_refusal_has_one_meaning(
    app: Desk, cause: str, status: str, code: str, name: str
) -> None:
    inputs = {"id": SEED["id"], "title": "Next", "revision": SEED["revision"]}
    if cause.isupper():  # the table's own refusal
        app.answer = STALE if cause == "STALE" else {"error": {"code": cause}}
    elif cause.isalpha():
        _break(app, cause)
    else:
        inputs["title"] = cause
    api = app.post("operations/edit", {"inputs": inputs, "key": KEY}).json()
    graphql = app.ask(EDIT, **inputs).json()
    assert (api["status"], api["code"]) == (status, code)
    assert graphql.pop("data", None) is None
    assert graphql == _error(name)


@pytest.mark.parametrize("query", [READ, SUBMIT])
@pytest.mark.parametrize("when", [0, 1, 2, "closing"])
def test_an_ended_session_gets_no_rows_but_hears_of_its_change(
    app: Desk, query: str, when: int | str
) -> None:
    # `when` counts finished operations.
    capture, close = app.runtime.observations.capture, app.runtime.host.close_scope
    end = app.runtime.identities.sessions.clear
    done: list[str] = []

    async def captured(*args: Any) -> None:
        await capture(*args)
        done.extend([args[1]] if args[3] == "succeeded" else [])
        if len(done) == when:
            end()

    async def closed(scope: Any) -> Any:
        if when == "closing":
            end()
        return await close(scope)

    app.runtime.observations.capture = captured
    app.runtime.host.close_scope = closed
    if when == 0:
        end()
    values = {"id": SEED["id"]} if query == READ else {"title": "Saved", "key": KEY}
    answer = app.ask(query, **values)
    if query == SUBMIT and when != 0:
        assert answer.json()["data"]["submitRequest"]["status"] == "applied"
        return
    assert (answer.status_code, answer.json()) == (401, _error("DENIED"))
    assert len(app.calls) == (2 if when == "closing" else when)


def test_the_first_refusal_is_the_only_error_and_no_row_leaves(app: Desk) -> None:
    for answer in (None, {"error": {"code": "DENIED"}}):  # the second read's
        app.answer = answer
        refused = app.ask(READ, id="x" * 65).json()
        assert refused == {"data": None, **_error("INVALID")}
