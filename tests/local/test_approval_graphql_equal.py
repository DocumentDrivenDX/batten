"""The API and GraphQL refuse alike, and an ended session gets no rows."""

import asyncio
import json
import subprocess
import sys
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from approval_desk.exposure import API_DIGEST
from batten.hosting.local import _graphql_route as route
from starlette.testclient import TestClient
from test_approval_graphql import KEY, ORIGIN, READ, SEED, SUBMIT, Memory, desk
from test_approval_graphql_install import _require_lintel, _runtime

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
    stall = (
        False  # the table answers, then never returns: only the host's deadline ends it
    )
    reached = 0  # calls that reached the table and stalled
    http: TestClient
    runtime: Any

    async def execute(self, *args: Any, **kwargs: Any) -> Mapping[str, object]:
        result = self.answer or await super().execute(*args, **kwargs)
        if self.stall:
            self.reached += 1
            await asyncio.Event().wait()
        return result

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


# Long enough for everything before the stall on a loaded runner. What stalls never answers, so
# the outcome does not depend on how long that work takes.
STALLED_DEADLINE = 2.0


def _hurry(app: Desk) -> Any:
    host = app.runtime.host
    host.config = replace(host.config, timeout_seconds=STALLED_DEADLINE)
    return host


def _error(code: str) -> dict[str, object]:
    return {"errors": [{"message": code, "extensions": {"code": code}}]}


def _break(app: Desk, cause: str) -> None:
    host, seen = app.runtime.host, []

    async def check(_actor: object, _operation: str) -> bool:
        if cause == "slow":
            await asyncio.Event().wait()  # never answers: only the deadline ends it
        seen.append(cause)
        return cause == "revoked" and len(seen) % 2 == 1

    if cause == "stopping":
        host.admitted = False
    elif cause == "full":
        host.config = replace(host.config, max_concurrency=0)
    else:
        app.runtime.identities.check = check
    if cause == "slow":
        _hurry(app)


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


@pytest.mark.parametrize("query", ["mutation { missing }", SUBMIT])
def test_a_change_that_saved_nothing_gets_the_last_check(app: Desk, query: str) -> None:
    close = app.runtime.host.close_scope

    async def closed(scope: Any) -> Any:
        app.runtime.identities.sessions.clear()
        return await close(scope)

    app.runtime.host.close_scope = closed
    app.answer = {"error": {"code": "DENIED"}}
    values = {"title": "Saved", "key": KEY} if query == SUBMIT else {}
    answer = app.ask(query, **values)
    assert (answer.status_code, answer.json()) == (401, _error("DENIED"))


def test_a_stalled_table_is_busy_or_uncertain(app: Desk) -> None:
    _hurry(app)
    app.stall = True
    api = app.post("operations/get", {"inputs": {"id": SEED["id"]}})
    assert (api.status_code, api.json()["code"]) == (503, "timeout")
    read = app.ask(READ, id=SEED["id"]).json()
    assert read == {"data": None, **_error("BUSY")}
    body = {"inputs": {"title": "Saved"}, "key": KEY}
    api = app.post("operations/submit", body)
    assert (api.status_code, api.json()["status"]) == (202, "uncertain")
    saved = app.ask(SUBMIT, title="Saved", key=KEY)
    unknown = {"status": "unknown", "invocationKey": KEY, "durability": "unknown"}
    assert (saved.status_code, saved.json()) == (
        200,
        {"data": {"submitRequest": unknown}},
    )
    assert len(app.rows) == 3  # both were saved before the stall
    assert (
        app.reached == 4
    )  # every call reached the table, so each refusal is its stall


def test_an_app_that_waits_on_itself_is_ended(
    app: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    from batten.lintel import asgi

    async def waits(*_args: object) -> None:
        await asyncio.Event().wait()

    host = _hurry(app)
    monkeypatch.setattr(asgi, "GRACE", 0.05)
    monkeypatch.setattr(route, "_answer", waits)
    answer = app.ask(READ).json()
    assert (answer, host._scopes) == (_error("LIMIT_EXCEEDED"), {})


async def test_a_stalled_record_root_change_stays_uncertain(app: Desk) -> None:
    from lintel.ports import RequestScope

    host, exposure = _hurry(app), app.runtime.application.graphql
    app.stall = True
    execution, _record, specs = route._adapter(host, exposure, route._load())
    roots: Any = {"record_roots": ("pretend",)}  # opens its own session
    execution._config = replace(execution._config, **roots)
    actor = app.runtime.identities.resolve(app.http.cookies["batten_local"])
    pins = {"api_digest": API_DIGEST, "consistency": "request-snapshot-1"}
    lease = await host.open_scope(actor, "r", **pins)
    ends, title = lease.deadline_monotonic, {"title": {"string": "Saved"}}
    scope = RequestScope("MA-001", API_DIGEST, "mutation", lease, "r", ends)
    async with execution.session(scope) as session:
        result = await session.invoke(specs["submit"].ref, title, KEY, None)
    await host.close_scope(lease)
    assert (result.status, len(app.rows), app.reached) == ("unknown", 2, 1)


@pytest.mark.integration
def test_these_pass_with_the_installed_lintel(request: pytest.FixtureRequest) -> None:
    """The native job has Lintel only in the approval runtime, so lend it from there."""
    runtime = _runtime(request.config.getoption("--approval-runtime"))
    _require_lintel(runtime, request.config.getoption("--require-lintel") is True)
    where = "import sysconfig; print(sysconfig.get_path('purelib'))"
    found = subprocess.check_output([str(runtime), "-I", "-c", where], text=True)
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-m", "not integration", __file__],
        cwd=request.config.rootpath,
        env={"PYTHONPATH": found.strip()},
        capture_output=True,
        text=True,
    )
    assert ran.returncode == 0, ran.stdout[-4000:] + ran.stderr[-2000:]
    print(ran.stdout.splitlines()[-1])
