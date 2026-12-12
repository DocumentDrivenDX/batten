"""List paging, resolver errors, and wrapped inputs on a host that has hooks."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path

from approval_desk.operations import PAGE_SIZE
from batten.contracts import Actor
from batten.hosting.local import _graphql_route as route
from starlette.testclient import TestClient
from test_approval_graphql import (
    KEY,
    ORIGIN,
    OTHER,
    SEED,
    Memory,
    codes,
    desk,
    post,
)

PAGE = (
    "query Page($after: String) { requests(first: "
    f"{PAGE_SIZE}, after: $after) {{"
    " edges { node { id } } pageInfo { hasNextPage endCursor } } }"
)
TOKEN_SIZE = 1205
ONE = "query One($id: ID!) { request(id: $id) { id } }"
SUBMIT = (
    "mutation Submit($title: String!, $key: String!) {"
    " submitRequest(title: $title, invocationKey: $key) { status } }"
)


def _row(index: int) -> dict[str, str]:
    return {
        "id": f"{index:032x}",
        "owner": "approval_alex",
        "title": "Lunch",
        "state": "submitted",
        "revision": "d" * 32,
        "decided_by": "",
    }


def _continuation(start: int) -> str:
    mark = f"p{start:04d}"
    return mark + ("x" * (TOKEN_SIZE - len(mark)))


class Pages(Memory):
    def __init__(self) -> None:
        super().__init__()
        self.rows = [_row(index) for index in range(51)]
        self.pages: list[tuple[str | None, int | None]] = []
        self._resume: dict[str, int] = {}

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
        if operation != "list_requests":
            return await super().execute(
                actor,
                operation,
                inputs,
                key=key,
                phase=phase,
                mutation=mutation,
                cursor=cursor,
                size=size,
            )
        self.calls.append(operation)
        if cursor is not None and cursor not in self._resume:
            return {"error": {"code": "INVALID_CURSOR"}}
        self.pages.append((cursor, size))
        start = 0 if cursor is None else self._resume[cursor]
        limit = 50 if size is None else size
        chunk = self.rows[start : start + limit]
        nxt = None
        if start + limit < len(self.rows):
            nxt = _continuation(start + limit)
            self._resume[nxt] = start + limit
        return {"table": {"rows": [dict(row) for row in chunk], "cursor": nxt}}


class Denied(Memory):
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
        if operation == "list_requests":
            self.calls.append(operation)
            return {"error": {"code": "DENIED", "detail": "secret-native"}}
        return await super().execute(
            actor,
            operation,
            inputs,
            key=key,
            phase=phase,
            mutation=mutation,
            cursor=cursor,
            size=size,
        )


def test_get_finds_a_row_past_the_first_page(tmp_path: Path) -> None:
    memory = Pages()
    runtime, _held = desk(tmp_path, memory)
    last = f"{50:032x}"
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        first = post(http, cookie, PAGE).json()
        token = first["data"]["requests"]["pageInfo"]["endCursor"]
        second = post(http, cookie, PAGE, {"after": token}).json()
        found = post(http, cookie, ONE, {"id": last}).json()
    edges = first["data"]["requests"]["edges"]
    assert len(edges) == PAGE_SIZE
    assert len(token) == TOKEN_SIZE
    assert first["data"]["requests"]["pageInfo"]["hasNextPage"] is True
    assert token not in json.dumps(edges)
    assert second["data"]["requests"]["edges"][0]["node"]["id"] == f"{PAGE_SIZE:032x}"
    assert found["data"]["request"]["id"] == last
    assert memory.pages == [(None, PAGE_SIZE), (token, PAGE_SIZE)]
    assert "get_request" in memory.calls


def _shipped_bytes(body: bytes) -> int:
    return (
        len(body)
        + len(b"content-length")
        + len(str(len(body)).encode())
        + len(b"content-type")
        + len(b"application/json")
    )


def test_largest_page_fits_the_shipped_limit(tmp_path: Path) -> None:
    memory = Pages()
    memory.rows = [
        {
            "id": f"{index:032x}",
            "owner": "approval_casey",
            "title": "\U0001f600" * 240,
            "state": "rejected",
            "revision": "d" * 32,
            "decided_by": "approval_casey",
        }
        for index in range(PAGE_SIZE * 2 + 1)
    ]
    query = (
        f"query Page($after: String) {{ requests(first: {PAGE_SIZE}, after: $after) {{"
        " edges { node { id owner title state revision decidedBy } }"
        " pageInfo { hasNextPage endCursor } } }"
    )
    runtime, _held = desk(tmp_path, memory, body_bytes=16384)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        first = post(http, cookie, query)
        token = first.json()["data"]["requests"]["pageInfo"]["endCursor"]
        second = post(http, cookie, query, {"after": token})
        empty = post(http, cookie, query, {"after": ""}).json()
        digits = post(http, cookie, query, {"after": "٥"}).json()
    opened = first.json()["data"]["requests"]
    followed = second.json()["data"]["requests"]
    sizes = (_shipped_bytes(first.content), _shipped_bytes(second.content))
    node = opened["edges"][0]["node"]
    assert node["owner"] == node["decidedBy"] == "casey"
    assert len(node["title"]) == 240
    assert first.status_code == 200 and second.status_code == 200
    assert len(opened["edges"]) == len(followed["edges"]) == PAGE_SIZE
    assert opened["pageInfo"]["hasNextPage"] is True
    assert followed["pageInfo"]["hasNextPage"] is True
    assert len(token) == len(followed["pageInfo"]["endCursor"]) == TOKEN_SIZE
    assert first.text.count(token) == 1
    assert followed["edges"][0]["node"]["id"] == f"{PAGE_SIZE:032x}"
    assert max(sizes) <= 16384
    assert codes(empty) == codes(digits) == {"INVALID"}
    assert "BUSY" not in json.dumps({"empty": empty, "digits": digits})


_FIELDS = (
    "edges { node { id owner title state revision decidedBy } }"
    " pageInfo { hasNextPage endCursor }"
)
_TOO_LARGE = {
    "errors": [
        {
            "message": "RESPONSE_TOO_LARGE",
            "extensions": {"code": "RESPONSE_TOO_LARGE"},
        }
    ]
}


def _wide(title: str, count: int) -> list[dict[str, str]]:
    return [
        {
            "id": f"{index:032x}",
            "owner": "approval_casey",
            "title": title,
            "state": "rejected",
            "revision": "d" * 32,
            "decided_by": "approval_casey",
        }
        for index in range(count)
    ]


def test_an_oversized_page_is_response_too_large(tmp_path: Path) -> None:
    memory = Pages()
    memory.rows = _wide("\u0001" * 240, PAGE_SIZE * 2 + 1)
    single = "query { requests(first: %d) { %s } }" % (PAGE_SIZE, _FIELDS)
    doubled = (
        "query { a: requests(first: %d) { %s } b: requests(first: %d) { %s } }"
        % (PAGE_SIZE, _FIELDS, PAGE_SIZE, _FIELDS)
    )
    runtime, _held = desk(tmp_path, memory, body_bytes=16384)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        wide = post(http, cookie, single)
        memory.rows = _wide("\U0001f600" * 240, PAGE_SIZE * 2 + 1)
        both = post(http, cookie, doubled)
    assert wide.status_code == both.status_code == 400
    assert wide.json() == both.json() == _TOO_LARGE


def test_one_row_with_a_continuation_fits(tmp_path: Path) -> None:
    memory = Pages()
    memory.rows = _wide("\u0001" * 240, 2)
    query = (
        "query Page($after: String) { one: requests(first: 1, after: $after) { "
        + _FIELDS
        + " } }"
    )
    runtime, _held = desk(tmp_path, memory, body_bytes=16384)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        first = post(http, cookie, query)
        token = first.json()["data"]["one"]["pageInfo"]["endCursor"]
        second = post(http, cookie, query, {"after": token})
    page = first.json()["data"]["one"]
    sizes = (_shipped_bytes(first.content), _shipped_bytes(second.content))
    assert first.status_code == second.status_code == 200
    assert page["edges"][0]["node"]["title"] == "\u0001" * 240
    assert page["pageInfo"]["hasNextPage"] is True
    assert len(token) == TOKEN_SIZE
    assert first.text.count(token) == 1
    assert second.json()["data"]["one"]["edges"][0]["node"]["id"] == f"{1:032x}"
    assert max(sizes) <= 16384


def _alias(letter: str) -> str:
    return letter * 64


class Recovered(Memory):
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
        result = await super().execute(
            actor,
            operation,
            inputs,
            key=key,
            phase=phase,
            mutation=mutation,
            cursor=cursor,
            size=size,
        )
        if operation != "edit_request":
            return result
        raw = result["table"]
        if not isinstance(raw, dict):
            return result
        return {"table": {**raw, "status": "recovered"}}


def test_the_largest_mutation_response_is_far_below_the_limit(tmp_path: Path) -> None:
    memory = Recovered()
    memory.rows = _wide("\u0001" * 240, 1)
    key = "a" * 8 + "-" + "b" * 4 + "-" + "c" * 4 + "-" + "d" * 4 + "-" + "e" * 12
    query = (
        "mutation Edit($id: ID!, $title: String!, $revision: String!, $key: String!) { "
        + _alias("a")
        + ": editRequest(id: $id, title: $title, revision: $revision, invocationKey: $key) { "
        + _alias("b")
        + ": status "
        + _alias("c")
        + ": invocationKey "
        + _alias("d")
        + ": durability } }"
    )
    runtime, _held = desk(tmp_path, memory, body_bytes=16384)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        response = post(
            http,
            runtime.identities.login("alex"),
            query,
            {
                "id": memory.rows[0]["id"],
                "title": "Lunch",
                "revision": memory.rows[0]["revision"],
                "key": key,
            },
        )
    record = response.json()["data"][_alias("a")]
    size = _shipped_bytes(response.content)
    assert memory.rows[0]["title"] == "\u0001" * 240
    assert record[_alias("b")] == "recovered"
    assert record[_alias("c")] == key
    assert record[_alias("d")] == "committed"
    assert response.status_code == 200
    assert size < 4096


def test_one_row_with_long_aliases_fits(tmp_path: Path) -> None:
    memory = Pages()
    memory.rows = _wide("\u0001" * 240, 2)
    names = [_alias(letter) for letter in "abcdefgh"]
    query = (
        "query Page($after: String) { "
        + names[0]
        + ": requests(first: 1, after: $after) { edges { node { "
        + names[1]
        + ": id "
        + names[2]
        + ": owner "
        + names[3]
        + ": title "
        + names[4]
        + ": state "
        + names[5]
        + ": revision "
        + names[6]
        + ": decidedBy } } pageInfo { hasNextPage "
        + names[7]
        + ": endCursor } } }"
    )
    runtime, _held = desk(tmp_path, memory, body_bytes=16384)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        first = post(http, runtime.identities.login("alex"), query)
    page = first.json()["data"][names[0]]
    node = page["edges"][0]["node"]
    assert first.status_code == 200
    assert node[names[3]] == "\u0001" * 240
    assert len(page["pageInfo"][names[7]]) == TOKEN_SIZE
    assert _shipped_bytes(first.content) <= 16384


def test_denied_list_and_resolver_text_stay_off_the_client(tmp_path: Path, caplog):
    runtime, _memory = desk(tmp_path, Denied())
    secret = "secret-token"

    async def boom(_parent: object, info: object, id: str) -> object:
        raise RuntimeError(secret)

    original = route.resolve_request
    setattr(route, "resolve_request", boom)
    try:
        with caplog.at_level(logging.ERROR, logger="batten.hosting.local.graphql"):
            with TestClient(
                runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)
            ) as http:
                cookie = runtime.identities.login("alex")
                denied = post(http, cookie, PAGE).json()
                broken = post(http, cookie, ONE, {"id": SEED["id"]}).json()
    finally:
        setattr(route, "resolve_request", original)
    shown = json.dumps({"denied": denied, "broken": broken})
    assert "secret-native" not in shown
    assert secret not in shown
    assert "DENIED" in json.dumps(denied)
    assert "BUSY" not in json.dumps(denied)
    assert "BUSY" in json.dumps(broken)
    assert secret in caplog.text


async def _passthrough(_call, _context, proceed):
    return await proceed()


def test_hooks_reject_wrapped_rest_inputs(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path, hooks={"submit": _passthrough})
    headers = {"origin": ORIGIN}
    submit = {"title": "Need a review", "key": "c" * 32}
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
        submitted = post(http, cookie, SUBMIT, submit).json()
    assert wrapped.status_code == 400
    assert wrapped.json()["status"] == "invalid"
    assert plain.json()["result"] == {"recovered": False, "durability": "committed"}
    assert submitted["data"]["submitRequest"]["status"] == "applied"
    assert memory.calls == ["submit_request", "submit_request"]
