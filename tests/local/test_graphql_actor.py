"""`x-batten-actor` names the person a page shows. It can refuse, never grant."""

import json
from collections import Counter
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_approval_graphql import (
    API_DIGEST,
    KEY,
    ORIGIN,
    OTHER,
    READ,
    SEED,
    SUBMIT,
    desk,
)

API = "/apps/approval-desk/api/"
CALLS = (
    ("graphql", {"query": READ, "variables": {"id": SEED["id"]}}),
    ("graphql", {"query": SUBMIT, "variables": {"title": "Fabricated", "key": KEY}}),
    ("operations/list", {"inputs": {}}),
    ("operations/submit", {"inputs": {"title": "Fabricated"}, "key": OTHER}),
)


def _send(http: TestClient, cookie: str | None, *people: str) -> list[tuple[int, str]]:
    http.cookies.clear()
    if cookie:
        http.cookies.set("batten_local", cookie, path=API.rstrip("/"))
    headers = [("origin", ORIGIN), ("x-lintel-api", API_DIGEST)]
    headers += [("x-batten-actor", person) for person in people]
    sent = [http.post(API + path, json=body, headers=headers) for path, body in CALLS]
    return [(answer.status_code, answer.text) for answer in sent]


@pytest.mark.parametrize(
    "people",
    [("alex",), ("",), ("Blake",), ("nobody",), ("blake", "alex"), ("blake", "blake")],
)
def test_anyone_but_the_signed_in_person_is_refused(
    tmp_path: Path, people: tuple[str, ...]
) -> None:
    runtime, memory = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        refused = _send(http, runtime.identities.login("blake"), *people)
        assert [status for status, _ in refused] == [409] * 4
        assert all('"ACTOR_CHANGED"' in text for _, text in refused[:2])
        assert {text for _, text in refused[2:]} == {'{"status":"actor_changed"}'}
        assert "blake" not in str(refused)
        assert memory.calls == []
        # Nothing was saved, so the same keys still work for the person they were sent for.
        again = _send(http, runtime.identities.login("alex"), "alex")
    assert [status for status, _ in again] == [200] * 4
    assert memory.calls.count("submit_request") == 2


def test_the_header_grants_nothing_and_may_be_left_out(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        signed_out = _send(http, None, "alex")
        assert [status for status, _ in signed_out] == [401, 401, 403, 403]
        assert memory.calls == []
        without = _send(http, runtime.identities.login("alex"))
    assert [status for status, _ in without] == [200] * 4


def test_operations_and_graphql_share_one_limit_on_refusal_frames(
    tmp_path: Path,
) -> None:
    runtime, _ = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        for _ in range(5):  # 20 requests of each kind, half of them GraphQL
            _send(http, None)
            _send(http, runtime.identities.login("blake"), "alex")
    (log,) = tmp_path.rglob("audit.jsonl")
    frames = [json.loads(line) for line in log.read_text().splitlines()]
    refused = [f for f in frames if f.get("operation") == "identity:refused"]
    assert Counter(f["status"] for f in refused) == {
        "no_session": 10,
        "actor_changed": 10,
    }
    limited = [f for f in refused if f.get("attributes") == {"limit_reached": True}]
    assert len(limited) == 2
