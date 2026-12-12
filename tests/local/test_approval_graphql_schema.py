"""The schema file is the API: the host checks it at start and its SHA-256 is the digest."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest
from approval_desk.exposure import API_DIGEST, graphql_exposure
from batten.hosting.local import LocalRuntime
from starlette.testclient import TestClient
from test_approval_graphql import ORIGIN, READ, SEED, desk, post

APP = Path(__file__).resolve().parents[2] / "examples/approval-desk"
FILE = (APP / "src/approval_desk/schema.graphql").read_bytes()
REQUEST = "request(id: ID!): Request\n"


def _with(tmp_path: Path, schema: bytes) -> tuple[LocalRuntime, list[str]]:
    runtime, memory = desk(tmp_path)
    exposure = replace(graphql_exposure(), schema=schema)
    runtime.application = replace(runtime.application, graphql=exposure)
    return runtime, memory.calls


def test_the_digest_is_the_file_and_the_readme_gives_it() -> None:
    assert API_DIGEST == hashlib.sha256(FILE).hexdigest()
    assert graphql_exposure().api_digest == API_DIGEST
    assert API_DIGEST in (APP / "README.md").read_text()


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (REQUEST, "", "Query.request(id: ID!): Request is missing"),
        ("  decidedBy: String!\n", "", "Request.decidedBy: String! is missing"),
        (REQUEST, REQUEST + "  more: Int\n", "Query.more: Int is not served"),
        ("after: String", "after: String, by: Int", "(after: String, by: Int, first: "),
        ("decision: String!, ", "", "revision: String!): CommandResult! should be "),
        ("first: Int!", "first: ID!", "first: ID!): RequestConnection! should be "),
        ("first: Int!", "first: Int! = 5", "first: Int! = default): "),
        (REQUEST, "request(id: ID!): String\n", "String should be request(id: ID!): "),
        ("type Query {", "type Query", "graphql schema is not valid: "),
        ("type Query", "type Empty\ntype Query", "graphql schema is not valid: "),
    ],
)
def test_a_schema_the_resolvers_do_not_serve_refuses_at_start(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    text = FILE.decode()
    assert text.count(old) == 1
    runtime, _calls = _with(tmp_path, text.replace(old, new).encode())
    with pytest.raises(ValueError) as refused:
        runtime.asgi()
    assert message in str(refused.value)


def test_argument_order_does_not_matter(tmp_path: Path) -> None:
    old, new = b"first: Int!, after: String", b"after: String, first: Int!"
    assert old in FILE
    _with(tmp_path, FILE.replace(old, new))[0].asgi()


def test_one_changed_byte_refuses_the_old_digest(tmp_path: Path) -> None:
    changed = FILE[:-1] + b" "
    runtime, calls = _with(tmp_path, changed)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie = runtime.identities.login("alex")
        values = {"id": SEED["id"]}
        old = post(http, cookie, READ, values)
        assert (old.status_code, calls) == (412, [])
        digest = hashlib.sha256(changed).hexdigest()
        assert post(http, cookie, READ, values, digest=digest).status_code == 200
