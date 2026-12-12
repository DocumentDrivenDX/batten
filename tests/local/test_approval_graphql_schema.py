"""The schema file is the API: the host checks it at start and its SHA-256 is the digest."""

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
ONE = "request(id: ID!): Request\n"
END = "durability: String! }\n"
SKIP = "directive @skip on FIELD"
SAME_SKIP = (
    b"directive @skip(if: Boolean!) on INLINE_FRAGMENT | FRAGMENT_SPREAD | FIELD"
)


def _with(tmp_path: Path, schema: bytes) -> tuple[LocalRuntime, list[str]]:
    runtime, memory = desk(tmp_path)
    exposure = replace(graphql_exposure(), schema=schema)
    runtime.application = replace(runtime.application, graphql=exposure)
    return runtime, memory.calls


def test_the_digest_is_the_file_and_the_readme_gives_it() -> None:
    digest = hashlib.sha256(FILE).hexdigest()
    assert digest == API_DIGEST == graphql_exposure().api_digest
    assert API_DIGEST in (APP / "README.md").read_text()


def test_an_old_digest_argument_is_refused() -> None:
    with pytest.raises(ValueError, match="schema file's bytes"):
        replace(graphql_exposure(), schema=API_DIGEST)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (ONE, "", "- type Query { request(id: ID!): Request"),
        (ONE, ONE + "more: Int\n", "+ type Query { more: Int"),
        ("after: String", "after: String, by: Int", "by: Int"),
        ("decision: String!, ", "", "- type Mutation { decideRequest("),
        ("first: Int!", "first: ID! = 5", "first: ID! = 5"),
        (ONE, "request(id: ID!): String\n", "(id: ID!): String"),
        (END, END + "type Extra { a: Int }", "+ type Extra"),
        (END, END + "enum Extra { A }", "+ enum Extra { A"),
        (END, END + "input Extra { a: Int }", "+ input Extra { a: Int"),
        (END, END + "interface Extra { a: Int }", "+ interface Extra"),
        (END, END + "type Subscription { a: Int }", "+ type Subscription"),
        (END, END + "directive @flag on FIELD", "+ directive @flag"),
        (END, END + "type Extra { a: Int } " + SKIP, "+ directive @skip on FIELD"),
        ("title: String!\n", "title: String! @deprecated\n", "@deprecated"),
        ("type Query", "schema { query: Q }\ntype Q", "+ type Q {"),
        ("type Query {", "type Query", "not valid"),
    ],
)
def test_any_other_schema_refuses_at_start(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    text = FILE.decode()
    assert text.count(old) == 1
    with pytest.raises(ValueError) as refused:
        _with(tmp_path, text.replace(old, new).encode())[0].asgi()
    assert message in str(refused.value)


def test_order_and_descriptions_start_but_change_the_digest(tmp_path: Path) -> None:
    changed = FILE.replace(b"first: Int!, after: String", b"after: String, first: Int!")
    changed = b'"Reads"\n' + changed + SAME_SKIP
    runtime, calls = _with(tmp_path, changed)
    with TestClient(runtime.asgi(), base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        cookie, values = runtime.identities.login("alex"), {"id": SEED["id"]}
        assert post(http, cookie, READ, values).status_code == 412
        assert calls == []
        digest = hashlib.sha256(changed).hexdigest()
        assert post(http, cookie, READ, values, digest=digest).status_code == 200
