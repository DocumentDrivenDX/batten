from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.contracts import Actor
from batten.hosting.databricks._admission import guest
from batten.hosting.databricks._routes import session_reply

ROSTER = {
    "id": "11@456",
    "key": "business-key",
    "email": "ana@example.org",
    "name": "ana@example.org",
    "roles": ["member"],
    "attributes": {"groups": ["engineers"]},
}
GROUP = dict(
    guest(
        Actor("user:ben@example.org", session="22@456"), frozenset({"worker"}), 1.0
    ).entry
)
INVITED = {
    "id": "33@456",
    "key": "person-0123",
    "email": "cam@example.org",
    "name": "cam@example.org",
    "roles": ["reviewer"],
}
SHOWN = {"id", "name", "email", "roles", "attributes"}


def answer(subject: str, entry: dict[str, Any]) -> dict[str, Any]:
    identities = SimpleNamespace(effective_people={subject: entry})
    request = SimpleNamespace(state=SimpleNamespace(actor=Actor(subject, session="s")))
    reply = session_reply(cast(Any, identities), cast(Any, request))
    return cast(dict[str, Any], json.loads(bytes(reply.body))["actor"])


@pytest.mark.parametrize(
    ("subject", "entry"),
    [
        ("user:ana@example.org", ROSTER),
        ("user:ben@example.org", GROUP),
        ("user:cam@example.org", INVITED),
    ],
    ids=["roster", "group", "invited"],
)
def test_the_session_answer_holds_the_listed_fields_and_never_the_key(
    subject: str, entry: dict[str, Any]
) -> None:
    shown = answer(subject, entry)
    assert shown == {k: v for k, v in entry.items() if k in SHOWN}
    assert "key" not in shown


def test_a_field_added_to_an_entry_does_not_reach_the_browser() -> None:
    shown = answer("user:ana@example.org", {**ROSTER, "internal": "secret"})
    assert "internal" not in shown
    assert set(shown) == set(SHOWN)
