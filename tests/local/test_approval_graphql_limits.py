"""GraphQL request limits, counted rather than timed."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import test_approval_graphql_install as installed
from approval_desk.exposure import API_DIGEST
from batten.hosting.local import _graphql_guard as guard
from batten.hosting.local import _graphql_route as route
from starlette.testclient import TestClient
from test_approval_graphql import (
    KEY,
    ORIGIN,
    OTHER,
    READ,
    SEED,
    codes,
    desk,
    post,
)

Client = tuple[TestClient, str, Any]


@pytest.fixture
def client(tmp_path: Path) -> Iterator[Client]:
    runtime, memory = desk(tmp_path, body_bytes=4096)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        yield http, str(runtime.identities.login("blake")), memory


def _no(response: Any, code: str, status: int = 400) -> None:
    assert response.status_code == status and codes(response.json()) == {code}


def _commented(count: int) -> str:
    return "#\n" * (count - 3) + "{ __typename }"


def _one(count: int) -> str:
    args = " ".join(f"a{i}: 1" for i in range(count))
    return "request(" + args + ") { id }"


def _field(count: int) -> str:
    return "{ " + _one(count) + " }"


def _args(count: int) -> str:
    sizes = [min(8, count - start) for start in range(0, count, 8)]
    return "{ " + " ".join(_one(size) for size in sizes) + " }"


def _vars(count: int) -> str:
    names = ", ".join(f"$v{i}: Int" for i in range(count))
    return f"query M({names}) {{ __typename }}"


def _deep(depth: int) -> str:
    return "{ " + "a { " * (depth - 1) + "a " + "} " * depth


def _aliases(count: int) -> str:
    names = " ".join(f"a{i}: __typename" for i in range(count))
    return "{ " + names + " }"


def _fields(steps: int) -> str:
    return '{ request(id: "x") { ' + "id " * (steps - 1) + "} }"


def _inline(steps: int) -> str:
    pairs, odd = divmod(steps, 2)
    body = "... { __typename } " * pairs + "__typename " * odd
    return "{ " + body + "}"


def _uses(steps: int) -> str:
    pairs, odd = divmod(steps, 2)
    body = "...F " * pairs + "__typename " * odd
    return "{ " + body + "} fragment F on Query { __typename }"


def _kind(query: str) -> str:
    import graphql  # Optional: the native job collects this file without it.

    return route._kind(graphql, query, None)


@pytest.mark.parametrize(
    ("build", "limit"),
    [
        (_commented, 500),
        (_field, 8),
        (_args, 16),
        (_vars, 16),
        (_deep, 7),
        (_aliases, 8),
        (_fields, 32),
        (_inline, 32),
        (_uses, 32),
    ],
)
def test_limit_holds_at_its_value(build: Callable[[int], str], limit: int) -> None:
    assert _kind(build(limit)) == "query"
    with pytest.raises(guard.QueryLimit):
        _kind(build(limit + 1))


def test_directive_arguments_count() -> None:
    query = _args(16).replace("{ id }", "{ id @include(if: true) }", 1)
    with pytest.raises(guard.QueryLimit):
        _kind(query)


def test_over_limit_answers_limit(client: Client) -> None:
    http, cookie, memory = client
    for query in (
        _commented(501),
        _args(17),
        _vars(17),
        _uses(33),
        "{ request(id: " + "[" * 300,
    ):
        _no(post(http, cookie, query), "LIMIT")
    assert not memory.calls


def test_body_byte_limit(client: Client) -> None:
    http, cookie, memory = client
    http.cookies.set("batten_local", cookie, path="/")
    body = json.dumps({"query": "{ __typename }"}).encode()
    headers = {
        "origin": ORIGIN,
        "content-type": "application/json",
        "x-lintel-api": API_DIGEST,
    }
    at = http.post(
        "/apps/approval-desk/api/graphql", content=body.ljust(4096), headers=headers
    )
    over = http.post(
        "/apps/approval-desk/api/graphql", content=body.ljust(4097), headers=headers
    )
    assert at.status_code == 200
    _no(over, "INVALID")
    assert not memory.calls


def test_doubling_fragments_stop_at_33_steps(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain = " ".join(
        f"fragment F{i} on Query {{ ...F{i + 1} ...F{i + 1} }}" for i in range(19)
    )
    query = "{ ...F0 } " + chain + " fragment F19 on Query { __typename }"
    steps: list[object] = []
    charge = guard._charge

    def counted(count: guard._Count, selection: object) -> None:
        steps.append(selection)
        charge(count, selection)

    monkeypatch.setattr(guard, "_charge", counted)
    http, cookie, memory = client
    _no(post(http, cookie, query), "LIMIT")
    assert len(steps) == 33 and not memory.calls


def test_introspection(client: Client) -> None:
    http, cookie, memory = client
    hidden = (
        "{ __schema { queryType { name } } }",
        '{ __type(name: "Request") { name } }',
        "{ ...F } fragment F on Query { __schema { queryType { name } } }",
        '{ __typename } fragment F on Query { other: __type(name: "A") { name } }',
    )
    for query in hidden:
        _no(post(http, cookie, query), "INVALID")
    served = post(http, cookie, "{ __typename }")
    assert served.status_code == 200
    assert served.json() == {"data": {"__typename": "Query"}}
    assert not memory.calls


def test_wrong_digest_skips_parse(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    import graphql

    parsed: list[str] = []
    real = graphql.parse

    def spy(source: str, **options: Any) -> object:
        parsed.append(source)
        return real(source, **options)

    monkeypatch.setattr(graphql, "parse", spy)
    http, cookie, memory = client
    for query in (READ, "{", _uses(33), "{ __schema { types { name } } }"):
        _no(post(http, cookie, query, digest="f" * 64), "API_MISMATCH", 412)
    unread = http.post(
        "/apps/approval-desk/api/graphql",
        content=b"{",
        headers={"origin": ORIGIN, "content-type": "application/json"},
    )
    _no(unread, "API_MISMATCH", 412)
    assert not parsed and not memory.calls


def test_operations_and_installed_documents(client: Client) -> None:
    row = "id owner title state revision decidedBy"
    out = "{ status invocationKey durability }"
    base = {"id": SEED["id"], "revision": SEED["revision"]}
    operations = (
        (
            "query List($first: Int!, $after: String) { requests(first: $first,"
            " after: $after) { edges { node { "
            + row
            + " } } pageInfo { hasNextPage endCursor } } }",
            {"first": 13},
        ),
        (
            "query Get($id: ID!) { request(id: $id) { " + row + " } }",
            {"id": base["id"]},
        ),
        (
            "mutation Submit($title: String!, $key: String!) { submitRequest"
            "(title: $title, invocationKey: $key) " + out + " }",
            {"title": "Need a review", "key": KEY},
        ),
        (
            "mutation Edit($id: ID!, $title: String!, $revision: String!,"
            " $key: String!) { editRequest(id: $id, title: $title, revision:"
            " $revision, invocationKey: $key) " + out + " }",
            {**base, "title": "Dinner", "key": OTHER},
        ),
        (
            "mutation Decide($id: ID!, $revision: String!, $decision: String!,"
            " $key: String!) { decideRequest(id: $id, revision: $revision,"
            " decision: $decision, invocationKey: $key) " + out + " }",
            {**base, "decision": "approved", "key": "e" * 32},
        ),
    )
    http, cookie, _memory = client
    for query, variables in operations:
        response = post(http, cookie, query, variables)
        assert response.status_code == 200 and response.json().get("errors") is None
    for query in (installed.PAGE, installed.ONE, installed.SUBMIT):
        _kind(query)


INVALID = {"message": "INVALID", "extensions": {"code": "INVALID"}}
HUGE = "9" * 40


@pytest.mark.parametrize(
    ("query", "variables"),
    [
        ("{ " + "z" * 900 + " }", None),
        ("{ requests(first: " + HUGE + ") { __typename } }", None),
        ("query($n: Int!) { requests(first: $n) { __typename } }", {"n": int(HUGE)}),
        (
            "{ __typename } "
            + " ".join(f"fragment F{i} on Query {{ __typename }}" for i in range(40)),
            None,
        ),
    ],
)
def test_library_refusal_is_a_fixed_code(
    client: Client, query: str, variables: dict[str, object] | None
) -> None:
    http, cookie, memory = client
    response = post(http, cookie, query, variables)
    assert response.json() == {"data": None, "errors": [INVALID]}
    assert not memory.calls


def test_deeply_nested_body_is_a_bad_request(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path, body_bytes=262144)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = str(runtime.identities.login("alex"))
        http.cookies.set("batten_local", cookie, path="/")
        response = http.post(
            "/apps/approval-desk/api/graphql",
            content=b"[" * 200_000,
            headers={
                "origin": ORIGIN,
                "content-type": "application/json",
                "x-lintel-api": API_DIGEST,
            },
        )
    _no(response, "INVALID")
    assert not memory.calls
