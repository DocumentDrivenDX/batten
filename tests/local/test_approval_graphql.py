from __future__ import annotations

import builtins
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest
from approval_desk.cli import application
from approval_desk.exposure import API_DIGEST
from approval_desk.operations import ApprovalOperations
from batten.capabilities import Hook
from batten.contracts import Actor, InstalledPerson, OperationCall
from batten.entitlements import EntitlementRow
from batten.hosting.local import LocalRuntime, LocalSettings
from fixture_people import installed
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
ASSETS = ROOT / "examples/approval-desk/web"
ORIGIN = "http://127.0.0.1:8820"
KEY = "a" * 32
OTHER = "b" * 32
SEED = {
    "id": "c" * 32,
    "owner": "approval_alex",
    "title": "Lunch",
    "state": "submitted",
    "revision": "d" * 32,
    "decided_by": "",
}
READ = (
    "query Read($id: ID!) { request(id: $id) { id owner title state revision decidedBy }"
    " requests(first: 10) { edges { node { id title } } pageInfo { hasNextPage } } }"
)
SUBMIT = (
    "mutation Submit($title: String!, $key: String!) {"
    " submitRequest(title: $title, invocationKey: $key)"
    " { status invocationKey durability } }"
)
DECIDE = (
    "mutation Decide($id: ID!, $revision: String!, $decision: String!, $key: String!) {"
    " decideRequest(id: $id, revision: $revision, decision: $decision, invocationKey: $key)"
    " { status } }"
)


class Memory:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.rows = [dict(SEED)]

    async def prepare(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def execute(
        self,
        actor: Actor,
        operation: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
        phase: str,
        mutation: bool,
        cursor: str | None = None,
        size: int | None = None,
    ) -> Mapping[str, object]:
        self.calls.append(operation)
        if operation == "list_requests":
            return {"table": {"rows": [dict(row) for row in self.rows], "cursor": None}}
        if operation == "get_request":
            wanted = _text(inputs["id"])
            found = [row for row in self.rows if row["id"] == wanted]
            return {"table": {"rows": [dict(row) for row in found], "cursor": None}}
        if operation == "submit_request":
            self.rows.append({
                "id": _text(inputs["id"]),
                "owner": "approval_" + actor.subject,
                "title": _text(inputs["title"]),
                "state": "submitted",
                "revision": _text(inputs["revision"]),
                "decided_by": "",
            })
        return _applied()


def _text(value: object) -> str:
    assert isinstance(value, Mapping)
    text = value["string"]
    assert isinstance(text, str)
    return text


def _applied() -> dict[str, object]:
    return {
        "table": {
            "status": "applied",
            "durability": "committed",
            "receipt": {"effects": [{"integerToken": "1"}]},
        }
    }


def desk(
    tmp_path: Path,
    memory: Memory | None = None,
    hooks: Mapping[str, Hook] | None = None,
    *,
    body_bytes: int = 65536,
) -> tuple[LocalRuntime, Memory]:
    memory = memory or Memory()
    base = application(MODEL, ASSETS)
    roles = {role: login for login, role in base.native_people.items()}
    people = installed(roles)
    definition = replace(base, execution=_execution(memory, people))
    if hooks:
        definition = replace(definition, hooks=hooks)
    runtime = LocalRuntime(
        definition, LocalSettings(tmp_path, 8820, 4, 30, body_bytes, 8, 60)
    )
    setattr(runtime.tables, "entitlement_rows", _seeded_rows)
    runtime.identities.ids = {person.login: person.id for person in people.values()}
    return runtime, memory


async def _seeded_rows(*_: object) -> list[EntitlementRow]:
    return [EntitlementRow("group", "reviewers", "decide", "request", "*", "allow")]


def _execution(memory: Memory, people: Mapping[str, InstalledPerson]):
    def execution(
        _tables: object, _opened: Mapping[str, InstalledPerson]
    ) -> ApprovalOperations:
        return ApprovalOperations(memory, people)

    return execution


def post(
    http: TestClient,
    cookie: str | None,
    query: str,
    variables: Mapping[str, object] | None = None,
    *,
    digest: str = API_DIGEST,
):
    http.cookies.clear()
    if cookie is not None:
        http.cookies.set("batten_local", cookie, path="/")
    body: dict[str, object] = {"query": query}
    if variables is not None:
        body["variables"] = variables
    return http.post(
        "/apps/approval-desk/api/graphql",
        json=body,
        headers={"origin": ORIGIN, "x-lintel-api": digest},
    )


def codes(body: Mapping[str, object]) -> set[object]:
    errors = body.get("errors")
    if not isinstance(errors, list):
        return set()
    found: set[object] = set()
    for item in errors:
        if isinstance(item, dict):
            extensions = item.get("extensions")
            if isinstance(extensions, dict):
                found.add(extensions.get("code"))
    return found


def test_allowed_read_and_submit(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        read = post(http, cookie, READ, {"id": SEED["id"]}).json()
        submitted = post(
            http, cookie, SUBMIT, {"title": "Need a review", "key": KEY}
        ).json()
    assert read["data"]["request"]["owner"] == "alex"
    assert read["data"]["request"]["id"] == SEED["id"]
    assert read["data"]["requests"]["edges"][0]["node"]["title"] == "Lunch"
    assert submitted["data"]["submitRequest"] == {
        "status": "applied",
        "invocationKey": KEY,
        "durability": "committed",
    }
    assert memory.calls[-1] == "submit_request"
    assert sorted(memory.calls[:-1]) == ["get_request", "list_requests"]


def test_decide_without_permission_never_reaches_the_table(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    variables = {
        "id": SEED["id"],
        "revision": SEED["revision"],
        "decision": "approved",
        "key": OTHER,
    }
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        refused = post(http, runtime.identities.login("alex"), DECIDE, variables).json()
    assert "DENIED" in codes(refused)
    assert refused["data"] is None
    assert "decide_request" not in memory.calls


def test_reviewer_decide_is_allowed(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    variables = {
        "id": SEED["id"],
        "revision": SEED["revision"],
        "decision": "approved",
        "key": OTHER,
    }
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        allowed = post(
            http, runtime.identities.login("blake"), DECIDE, variables
        ).json()
    assert allowed["data"]["decideRequest"]["status"] == "applied"
    assert memory.calls == ["get_request", "decide_request"]


def test_malformed_unauthenticated_and_wrong_pin(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        anonymous = post(http, None, READ, {"id": SEED["id"]})
        http.cookies.set("batten_local", str(cookie), path="/")
        broken = http.post(
            "/apps/approval-desk/api/graphql",
            content=b"{",
            headers={
                "origin": ORIGIN,
                "content-type": "application/json",
                "x-lintel-api": API_DIGEST,
            },
        )
        mismatch = post(http, cookie, READ, {"id": SEED["id"]}, digest="f" * 64)
    assert anonymous.status_code == 401
    assert anonymous.json()["errors"][0]["extensions"]["code"] == "DENIED"
    assert broken.status_code == 400
    assert mismatch.status_code == 412
    assert memory.calls == []


def test_audit_records_the_success_and_the_refusal(tmp_path: Path) -> None:
    runtime, _memory = desk(tmp_path)
    variables = {
        "id": SEED["id"],
        "revision": SEED["revision"],
        "decision": "approved",
        "key": OTHER,
    }
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        assert (
            post(
                http, cookie, SUBMIT, {"title": "Need a review", "key": KEY}
            ).status_code
            == 200
        )
        assert post(http, cookie, DECIDE, variables).status_code == 200
    frames = [
        json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()
    ]
    audits = [frame for frame in frames if frame["type"] == "audit"]

    def seen(operation: str, status: str, mutation: bool) -> bool:
        return any(
            frame["actor"] == "alex"
            and frame["operation"] == operation
            and frame["status"] == status
            and frame["mutation"] is mutation
            for frame in audits
        )

    assert seen("submit", "succeeded", True)
    assert seen("decide", "denied", True)
    assert not seen("decide", "started", True)


def test_host_starts_when_the_lintel_extra_is_missing(tmp_path: Path) -> None:
    runtime, _memory = desk(tmp_path)
    real = builtins.__import__

    def blocked(
        name: str,
        globals: Mapping[str, object] | None = None,
        locals: Mapping[str, object] | None = None,
        fromlist: Sequence[str] | None = (),
        level: int = 0,
    ) -> ModuleType:
        root = name.split(".", 1)[0]
        if name.startswith("batten.lintel") or root in {
            "lintel",
            "graphql",
            "umf_access_generated_executor",
        }:
            raise ImportError(name)
        return real(name, globals, locals, fromlist, level)

    setattr(builtins, "__import__", blocked)
    try:
        app = runtime.asgi()
        with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
            missing = http.post(
                "/apps/approval-desk/api/graphql",
                json={"query": READ},
                headers={"origin": ORIGIN},
            )
            page = http.get("/")
    finally:
        setattr(builtins, "__import__", real)
    assert missing.status_code == 404
    assert page.status_code == 200


async def test_plain_string_results_stay_unwrapped() -> None:
    memory = Memory()
    operations = ApprovalOperations(memory, installed({"approval_alex": "alex"}))
    actor = Actor("alex")
    listed = await operations.invoke(OperationCall("list", {}, actor))
    submitted = await operations.invoke(
        OperationCall("submit", {"title": "Hello"}, actor, KEY)
    )
    rows = cast(list[dict[str, str]], listed.result["rows"])
    assert rows[0]["owner"] == "alex"
    assert set(submitted.result) == {"recovered", "durability"}
    wrapped = await operations.invoke(
        OperationCall("submit", {"title": {"string": "Hello"}}, actor, OTHER)
    )
    assert wrapped.status == "invalid"
    assert memory.calls == ["list_requests", "submit_request"]


def test_rest_rejects_wrapped_inputs(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    headers = {"origin": ORIGIN}
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        http.cookies.set("batten_local", str(cookie), path="/")
        wrapped = http.post(
            "/apps/approval-desk/api/operations/submit",
            json={"inputs": {"title": {"string": "Hello"}}, "key": KEY},
            headers=headers,
        )
        plain = http.post(
            "/apps/approval-desk/api/operations/submit",
            json={"inputs": {"title": "Hello"}, "key": OTHER},
            headers=headers,
        )
    assert wrapped.status_code == 400
    assert wrapped.json()["status"] == "invalid"
    assert plain.status_code == 200
    assert plain.json()["result"] == {"recovered": False, "durability": "committed"}
    assert memory.calls == ["submit_request"]


def test_a_refused_mutation_stores_nothing(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    long = "a" * 65
    repeated = (
        'mutation { submitRequest(title: "Hello", invocationKey: "%s")'
        " { a: status b: status } }" % KEY
    )
    doubled = (
        'mutation { a: submitRequest(title: "Hello", invocationKey: "%s")'
        ' { status } b: editRequest(id: "%s", title: "Next", revision: "%s",'
        ' invocationKey: "%s") { status } }'
        % (KEY, SEED["id"], SEED["revision"], OTHER)
    )
    aliased = (
        'mutation { %s: submitRequest(title: "Hello", invocationKey: "%s")'
        " { status } }" % (long, KEY)
    )
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        refused = [post(http, cookie, query) for query in (aliased, repeated, doubled)]
    path = tmp_path / "audit.jsonl"
    text = path.read_text() if path.exists() else ""
    frames = [json.loads(line) for line in text.splitlines() if line]
    audits = [frame for frame in frames if frame.get("type") == "audit"]
    assert [item.status_code for item in refused] == [400, 400, 400]
    assert [codes(item.json()) for item in refused] == [{"INVALID"}] * 3
    assert memory.calls == []
    assert audits == []


def test_a_control_character_in_a_new_title_is_invalid(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        opened = post(
            http,
            runtime.identities.login("alex"),
            SUBMIT,
            {"title": "Need \u0001 review", "key": KEY},
        )
    assert codes(opened.json()) == {"INVALID"}
    assert opened.json()["data"] is None
    assert memory.calls == []
    assert "BUSY" not in opened.text


def test_body_and_query_shape_are_bounded(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    wide = json.dumps({"query": "query { __typename }" + (" " * (200 * 1024))}).encode()
    aliases = "query { " + " ".join(f"a{i}: __typename" for i in range(9)) + " }"
    deep = "query { a { b { c { d { e { f { g { h } } } } } } } }"
    costly = 'query { request(id: "x") { ' + " ".join(["id"] * 32) + " } }"
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        http.cookies.set("batten_local", str(cookie), path="/")
        huge = http.post(
            "/apps/approval-desk/api/graphql",
            content=wide,
            headers={
                "origin": ORIGIN,
                "content-type": "application/json",
                "x-lintel-api": API_DIGEST,
            },
        )
        refused = [post(http, cookie, query) for query in (aliases, deep, costly)]
    assert len(wide) > 65536
    assert huge.status_code == 400
    assert huge.json()["errors"][0]["extensions"]["code"] == "INVALID"
    assert [item.status_code for item in refused] == [400, 400, 400]
    assert [codes(item.json()) for item in refused] == [{"LIMIT"}, {"LIMIT"}, {"LIMIT"}]
    assert memory.calls == []


def test_each_permission_check_stops_the_table(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    original = runtime.identities.check
    seen = {"decide": 0}

    async def check(actor: Actor, operation: str) -> bool:
        if operation != "decide":
            return await original(actor, operation)
        seen["decide"] += 1
        return seen["decide"] == 1

    setattr(runtime.identities, "check", check)
    variables = {
        "id": SEED["id"],
        "revision": SEED["revision"],
        "decision": "approved",
        "key": OTHER,
    }
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        refused = post(
            http, runtime.identities.login("blake"), DECIDE, variables
        ).json()
    frames = [
        json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()
    ]
    audits = [frame for frame in frames if frame["type"] == "audit"]
    assert "DENIED" in codes(refused)
    assert refused["data"] is None
    assert "decide_request" not in memory.calls
    assert seen["decide"] == 2
    decide = {
        frame["status"]
        for frame in audits
        if frame["actor"] == "blake" and frame["operation"] == "decide"
    }
    assert {"started", "denied"} <= decide


def test_graphql_refuses_a_response_limit_under_4096(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="4096"):
        desk(tmp_path, body_bytes=4095)
    runtime, _memory = desk(tmp_path, body_bytes=4096)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        started = http.get("/")
    assert started.status_code == 200
