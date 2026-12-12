"""The moved address serves a browser session: the login cookie jar reaches it with no hand copying."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from approval_desk.exposure import API_DIGEST
from batten.hosting.local._exact_route import route_path
from starlette.testclient import TestClient
from starlette.types import Scope
from test_approval_graphql import ORIGIN, READ, SEED, desk

ADDRESS = "/apps/approval-desk/api/graphql"
LOGIN = "/apps/approval-desk/api/local-session"
OLD = ("/apps/approval-desk/graphql", "/apps/approval-desk/graphql/")


def test_route_path_respects_root_path_boundaries() -> None:
    assert (
        route_path(
            cast(
                Scope,
                {
                    "path": "/apps/approval-deskx/api/graphql",
                    "root_path": "/apps/approval-desk",
                },
            )
        )
        == "/apps/approval-deskx/api/graphql"
    )
    assert (
        route_path(
            cast(
                Scope,
                {"path": "/apps/approval-desk", "root_path": "/apps/approval-desk"},
            )
        )
        == ""
    )


def _login(http: TestClient) -> None:
    logged_in = http.post(LOGIN, json={"actor": "alex"}, headers={"origin": ORIGIN})
    assert logged_in.status_code == 200
    assert "batten_local=" in logged_in.headers.get("set-cookie", "")


def test_login_then_read_with_the_clients_own_cookie_jar(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        _login(http)
        # No cookie is copied by hand; the client's own jar carries batten_local.
        read = http.post(
            ADDRESS,
            json={"query": READ, "variables": {"id": SEED["id"]}},
            headers={"origin": ORIGIN, "x-lintel-api": API_DIGEST},
        )
    assert read.status_code == 200
    assert read.json()["data"]["request"]["id"] == SEED["id"]
    assert sorted(memory.calls) == ["get_request", "list_requests"]


def test_the_new_address_does_not_redirect(tmp_path: Path) -> None:
    runtime, _memory = desk(tmp_path)
    with TestClient(
        runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1), follow_redirects=False
    ) as http:
        _login(http)
        answered = http.post(
            ADDRESS,
            json={"query": READ, "variables": {"id": SEED["id"]}},
            headers={"origin": ORIGIN, "x-lintel-api": API_DIGEST},
        )
    assert answered.status_code == 200
    assert answered.history == []


def test_both_old_addresses_are_404(tmp_path: Path) -> None:
    runtime, _memory = desk(tmp_path)
    with TestClient(
        runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1), follow_redirects=False
    ) as http:
        _login(http)
        for path in OLD:
            gone = http.post(
                path,
                json={"query": READ, "variables": {"id": SEED["id"]}},
                headers={"origin": ORIGIN, "x-lintel-api": API_DIGEST},
            )
            assert gone.status_code == 404
            assert gone.history == []


def test_longer_path_is_404_and_get_is_405(tmp_path: Path) -> None:
    runtime, _memory = desk(tmp_path)
    with TestClient(
        runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1), follow_redirects=False
    ) as http:
        _login(http)
        trailing_slash = http.post(
            ADDRESS + "/",
            json={"query": READ, "variables": {"id": SEED["id"]}},
            headers={"origin": ORIGIN, "x-lintel-api": API_DIGEST},
        )
        longer = http.post(
            ADDRESS + "/extra",
            json={"query": READ, "variables": {"id": SEED["id"]}},
            headers={"origin": ORIGIN, "x-lintel-api": API_DIGEST},
        )
        get = http.get(ADDRESS, headers={"origin": ORIGIN, "x-lintel-api": API_DIGEST})
    assert trailing_slash.status_code == 307
    assert trailing_slash.headers["location"].endswith(ADDRESS)
    assert longer.status_code == 404
    assert get.status_code == 405


def test_forged_requests_are_refused_before_the_table(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    body = {"query": READ, "variables": {"id": SEED["id"]}}
    headers = {"x-lintel-api": API_DIGEST}
    with TestClient(
        runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1), follow_redirects=False
    ) as http:
        _login(http)
        foreign = http.post(
            ADDRESS, json=body, headers={**headers, "origin": "http://evil.example"}
        )
        # The right host on another port is the same site, so only the exact
        # Origin check refuses it.
        wrong_port = http.post(
            ADDRESS, json=body, headers={**headers, "origin": "http://127.0.0.1:9999"}
        )
        no_origin = http.post(ADDRESS, json=body, headers=headers)
    assert foreign.status_code == 403
    assert wrong_port.status_code == 403
    assert no_origin.status_code == 403
    assert memory.calls == []
