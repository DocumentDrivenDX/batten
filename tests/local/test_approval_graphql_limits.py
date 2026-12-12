"""GraphQL request limits, counted rather than timed."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import graphql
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


def _commented(tokens: int) -> str:
    """A comment is a token, and `{ __typename }` is three."""
    return "#\n" * (tokens - 3) + "{ __typename }"


def _on_field(count: int) -> str:
    return " ".join(f"a{index}: 1" for index in range(count))


def _arguments(total: int) -> str:
    groups = [min(8, total - start) for start in range(0, total, 8)]
    fields = " ".join(f"request({_on_field(size)}) {{ id }}" for size in groups)
    return "{ " + fields + " }"


def _variables(count: int) -> str:
    declared = ", ".join(f"$v{index}: Int" for index in range(count))
    return f"query Many({declared}) {{ __typename }}"


def _deep(depth: int) -> str:
    return "{ " + "a { " * (depth - 1) + "a " + "} " * depth


def _aliases(count: int) -> str:
    return "{ " + " ".join(f"a{index}: __typename" for index in range(count)) + " }"


def _fields(steps: int) -> str:
    return '{ request(id: "x") { ' + "id " * (steps - 1) + "} }"


def _inline(steps: int) -> str:
    """Each inline fragment and the field in it are one step each."""
    pairs, odd = divmod(steps, 2)
    return "{ " + "... { __typename } " * pairs + "__typename " * odd + "}"


def _uses(steps: int) -> str:
    """One field in a fragment: each use is that field and the use itself."""
    pairs, odd = divmod(steps, 2)
    body = "...F " * pairs + "__typename " * odd
    return "{ " + body + "} fragment F on Query { __typename }"


def _checked(query: str) -> str:
    return route._kind(graphql, query, None)


@pytest.mark.parametrize(
    ("build", "limit"),
    [
        (_commented, 500),
        (lambda count: "{ request(" + _on_field(count) + ") { id } }", 8),
        (_arguments, 16),
        (_variables, 16),
        (_deep, 7),
        (_aliases, 8),
        (_fields, 32),
        (_inline, 32),
        (_uses, 32),
    ],
    ids=(
        "tokens",
        "field-arguments",
        "arguments",
        "variables",
        "depth",
        "aliases",
        "fields",
        "inline-fragments",
        "fragment-uses",
    ),
)
def test_each_limit_holds_at_its_value_and_refuses_over_it(
    build: Callable[[int], str], limit: int
) -> None:
    assert _checked(build(limit)) == "query"
    with pytest.raises(guard.QueryLimit):
        _checked(build(limit + 1))


def test_directive_arguments_count_toward_all_arguments() -> None:
    query = _arguments(16).replace("{ id }", "{ id @include(if: true) }", 1)
    with pytest.raises(guard.QueryLimit):
        _checked(query)


def test_over_a_limit_is_answered_limit(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    over = (
        _commented(501),
        _arguments(17),
        _variables(17),
        _uses(33),
        "{ request(id: " + "[" * 300,
    )
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        refused = [post(http, cookie, query) for query in over]
    assert [item.status_code for item in refused] == [400] * len(over)
    assert [codes(item.json()) for item in refused] == [{"LIMIT"}] * len(over)
    assert memory.calls == []


def test_a_body_at_the_byte_limit_is_read_and_one_over_is_not(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path, body_bytes=4096)
    body = json.dumps({"query": "{ __typename }"}).encode()
    headers = {
        "origin": ORIGIN,
        "content-type": "application/json",
        "x-lintel-api": API_DIGEST,
    }
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        http.cookies.set("batten_local", str(cookie), path="/")
        at, over = (
            http.post(
                "/apps/approval-desk/graphql",
                content=body.ljust(size),
                headers=headers,
            )
            for size in (4096, 4097)
        )
    assert at.status_code == 200
    assert over.status_code == 400
    assert codes(over.json()) == {"INVALID"}
    assert memory.calls == []


def test_doubling_fragments_are_refused_within_32_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fragments = " ".join(
        f"fragment F{index} on Query {{ ...F{index + 1} ...F{index + 1} }}"
        for index in range(19)
    )
    query = "{ ...F0 } " + fragments + " fragment F19 on Query { __typename }"
    charge = guard._charge
    steps: list[object] = []

    def counted(count: guard._Count, selection: object) -> None:
        steps.append(selection)
        charge(count, selection)

    monkeypatch.setattr(guard, "_charge", counted)
    runtime, memory = desk(tmp_path)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        refused = post(http, runtime.identities.login("alex"), query)
    assert refused.status_code == 400
    assert codes(refused.json()) == {"LIMIT"}
    # 32 steps are admitted, and the walk stops on the next one.
    assert len(steps) == guard.MAX_STEPS + 1
    assert memory.calls == []


def test_introspection_is_off_and_typename_is_served(tmp_path: Path) -> None:
    runtime, memory = desk(tmp_path)
    hidden = (
        "{ __schema { queryType { name } } }",
        '{ __type(name: "Request") { name } }',
        "{ ...F } fragment F on Query { __schema { queryType { name } } }",
        '{ __typename } fragment F on Query { other: __type(name: "A") { name } }',
    )
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        refused = [post(http, cookie, query) for query in hidden]
        served = post(http, cookie, "{ __typename }")
    assert [item.status_code for item in refused] == [400] * len(hidden)
    assert [codes(item.json()) for item in refused] == [{"INVALID"}] * len(hidden)
    assert served.status_code == 200
    assert served.json() == {"data": {"__typename": "Query"}}
    assert memory.calls == []


def test_a_wrong_digest_is_refused_before_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed: list[str] = []
    real = graphql.parse

    def spy(source: str, **options: Any) -> object:
        parsed.append(source)
        return real(source, **options)

    monkeypatch.setattr(graphql, "parse", spy)
    runtime, memory = desk(tmp_path)
    queries = (READ, "{", _uses(33), "{ __schema { types { name } } }")
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        refused = [post(http, cookie, query, digest="f" * 64) for query in queries]
        http.cookies.set("batten_local", str(cookie), path="/")
        unread = http.post(
            "/apps/approval-desk/graphql",
            content=b"{",
            headers={"origin": ORIGIN, "content-type": "application/json"},
        )
    assert [item.status_code for item in (*refused, unread)] == [412] * 5
    assert codes(unread.json()) == {"API_MISMATCH"}
    assert parsed == []
    assert memory.calls == []


def test_the_five_operations_and_the_installed_queries_fit(tmp_path: Path) -> None:
    row = "id owner title state revision decidedBy"
    result = "{ status invocationKey durability }"
    change = {"id": SEED["id"], "revision": SEED["revision"]}
    operations = (
        (
            "query List($first: Int!, $after: String) {"
            " requests(first: $first, after: $after) {"
            f" edges {{ node {{ {row} }} }} pageInfo {{ hasNextPage endCursor }} }} }}",
            {"first": 13},
        ),
        (f"query Get($id: ID!) {{ request(id: $id) {{ {row} }} }}", {"id": SEED["id"]}),
        (
            "mutation Submit($title: String!, $key: String!) {"
            f" submitRequest(title: $title, invocationKey: $key) {result} }}",
            {"title": "Need a review", "key": KEY},
        ),
        (
            "mutation Edit($id: ID!, $title: String!, $revision: String!,"
            " $key: String!) { editRequest(id: $id, title: $title,"
            f" revision: $revision, invocationKey: $key) {result} }}",
            {**change, "title": "Dinner", "key": OTHER},
        ),
        (
            "mutation Decide($id: ID!, $revision: String!, $decision: String!,"
            " $key: String!) { decideRequest(id: $id, revision: $revision,"
            f" decision: $decision, invocationKey: $key) {result} }}",
            {**change, "decision": "approved", "key": "e" * 32},
        ),
    )
    runtime, _memory = desk(tmp_path, body_bytes=16384)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("blake")
        answers = [post(http, cookie, *item) for item in operations]
    assert [item.status_code for item in answers] == [200] * 5
    assert [item.json().get("errors") for item in answers] == [None] * 5
    for query in (installed.PAGE, installed.ONE, installed.SUBMIT):
        _checked(query)
