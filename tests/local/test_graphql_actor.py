"""A stale browser identity is refused before a GraphQL table call."""

from pathlib import Path

from starlette.testclient import TestClient
from test_approval_graphql import API_DIGEST, KEY, ORIGIN, READ, SEED, SUBMIT, desk


def test_stale_actor_header_refuses_read_and_change_before_table(
    tmp_path: Path,
) -> None:
    runtime, memory = desk(tmp_path)
    cookie = runtime.identities.login("alex")
    runtime.identities.logout(cookie)
    cookie = runtime.identities.login("blake")
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        headers = {
            "origin": ORIGIN,
            "x-lintel-api": API_DIGEST,
            "x-batten-actor": "alex",
        }
        http.cookies.set("batten_local", str(cookie), path="/apps/approval-desk/api")
        read = http.post(
            "/apps/approval-desk/api/graphql",
            json={"query": READ, "variables": {"id": SEED["id"]}},
            headers=headers,
        )
        change = http.post(
            "/apps/approval-desk/api/graphql",
            json={"query": SUBMIT, "variables": {"title": "Fabricated", "key": KEY}},
            headers=headers,
        )
    assert read.status_code == change.status_code == 409
    assert read.json()["errors"][0]["extensions"]["code"] == "ACTOR_CHANGED"
    assert "blake" not in read.text + change.text
    assert memory.calls == []
