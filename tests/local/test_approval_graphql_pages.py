"""List paging, resolver errors, and wrapped inputs on a host that has hooks."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path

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
    "query Page($after: String) { requests(first: 50, after: $after) {"
    " edges { cursor node { id } } pageInfo { hasNextPage endCursor } } }"
)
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


class Pages(Memory):
    def __init__(self) -> None:
        super().__init__()
        self.rows = [_row(index) for index in range(51)]
        self.pages: list[tuple[str | None, int | None]] = []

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
        if cursor is not None and (not cursor.isdigit() or len(cursor) > 2):
            return {"error": {"code": "INVALID_CURSOR"}}
        self.pages.append((cursor, size))
        start = int(cursor) if cursor else 0
        limit = 50 if size is None else size
        chunk = self.rows[start : start + limit]
        nxt = None if start + limit >= len(self.rows) else str(start + limit)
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
    assert len(edges) == 50
    assert first["data"]["requests"]["pageInfo"]["hasNextPage"] is True
    assert token != edges[0]["node"]["id"]
    assert second["data"]["requests"]["edges"][0]["node"]["id"] == last
    assert second["data"]["requests"]["pageInfo"]["hasNextPage"] is False
    assert found["data"]["request"]["id"] == last
    assert memory.pages == [(None, 50), (None, 50), ("50", 50)]
    assert "get_request" in memory.calls


def test_every_returned_cursor_resumes(tmp_path: Path) -> None:
    memory = Pages()
    ids = [row["id"] for row in memory.rows]
    query = (
        "query Page($after: String) { requests(first: 10, after: $after) {"
        " edges { cursor node { id } } pageInfo { hasNextPage } } }"
    )
    runtime, _held = desk(tmp_path, memory)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        seen: list[str] = []
        after: str | None = None
        while True:
            variables = {"after": after} if after else None
            body = post(http, cookie, query, variables).json()
            edges = body["data"]["requests"]["edges"]
            start = len(seen)
            seen.extend(edge["node"]["id"] for edge in edges)
            for offset, edge in enumerate(edges):
                resumed = post(http, cookie, query, {"after": edge["cursor"]}).json()
                got = [
                    item["node"]["id"] for item in resumed["data"]["requests"]["edges"]
                ]
                assert got == ids[start + offset + 1 :][:10]
                assert "errors" not in resumed
            if not body["data"]["requests"]["pageInfo"]["hasNextPage"]:
                break
            after = edges[-1]["cursor"]
        refused = post(http, cookie, query, {"after": ids[0]}).json()
    assert seen == ids
    assert codes(refused) == {"INVALID"}
    assert "BUSY" not in json.dumps(refused)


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
