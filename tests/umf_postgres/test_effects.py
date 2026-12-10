"""The reply check of the bundled application worker: accepted whole or not at all."""

from __future__ import annotations

from typing import Any

import pytest
from batten.umf_postgres.local._effects import MAX_EFFECTS, parse_reply

RECORDS: dict[str, dict[str, Any]] = {
    "week": {"id": "week", "key": "id", "fields": ["id", "state"]},
    "entry": {"id": "entry", "key": "id", "fields": ["id", "week", "locked"]},
}
OK = {"ok": True}


def reply(effects: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"outcome": OK, "effects": effects, "messages": [], **extra}


def update(record: str, key: str, **values: Any) -> dict[str, Any]:
    return {"record": record, "kind": "update", "key": key, "values": values}


def test_profile_one_keeps_one_effect_for_a_success() -> None:
    one = {"outcome": OK, "effects": [update("week", "w1", state="submitted")]}
    assert len(parse_reply(one, RECORDS, multi=False).effects) == 1
    with pytest.raises(ValueError, match="effect count"):
        parse_reply({"outcome": OK, "effects": []}, RECORDS, multi=False)
    two = {"outcome": OK, "effects": [update("week", "w1", state="a")] * 2}
    with pytest.raises(ValueError, match="effect count"):
        parse_reply(two, RECORDS, multi=False)
    with pytest.raises(ValueError, match="unexpected members"):
        parse_reply(reply([update("week", "w1", state="a")]), RECORDS, multi=False)


def test_profile_two_accepts_an_ordered_list_and_none() -> None:
    effects = [
        update("week", "w1", state="submitted"),
        update("entry", "e1", locked=True),
        {"record": "entry", "kind": "delete", "key": "e2"},
        {"record": "entry", "kind": "insert", "values": {"id": "e3", "week": "w1"}},
    ]
    parsed = parse_reply(reply(effects), RECORDS, multi=True)
    assert [e["key" if "key" in e else "values"] for e in parsed.effects][:3] == [
        "w1",
        "e1",
        "e2",
    ]
    assert parse_reply(reply([]), RECORDS, multi=True).effects == ()


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (reply([update("week", "w1", state="a")] * 2), "same row"),
        (reply([update("nope", "w1", state="a")]), "undeclared record"),
        (reply([update("week", "w1", missing="a")]), "fields"),
        (reply([update("week", "w1")]), "fields"),
        (reply([{"record": "week", "kind": "merge", "key": "w1"}]), "unsupported"),
        (reply([{"record": "week", "kind": "delete", "key": True}]), "usable key"),
        (
            reply([{"record": "week", "kind": "insert", "values": {"state": "a"}}]),
            "key",
        ),
        (
            reply([{"record": "week", "kind": "delete", "key": "w", "x": 1}]),
            "unsupported",
        ),
        (
            reply([update("week", str(n), state="a") for n in range(MAX_EFFECTS + 1)]),
            "limit",
        ),
        (
            {
                "outcome": {"ok": False, "code": "X"},
                "effects": [update("week", "w", state="a")],
                "messages": [],
            },
            "refusal",
        ),
        (
            {
                "outcome": {"ok": False, "code": "X"},
                "effects": [],
                "messages": [{"x": 1}],
            },
            "refusal",
        ),
        ({"outcome": {"ok": "yes"}, "effects": [], "messages": []}, "bounded outcome"),
        ({"outcome": OK, "effects": {}, "messages": []}, "lists"),
        ([], "not an object"),
    ],
)
def test_a_bad_reply_is_refused_whole(bad: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_reply(bad, RECORDS, multi=True)


def test_the_limit_is_inclusive() -> None:
    full = reply([update("week", str(n), state="a") for n in range(MAX_EFFECTS)])
    assert len(parse_reply(full, RECORDS, multi=True).effects) == MAX_EFFECTS


def test_a_profile_two_reply_may_omit_messages() -> None:
    bare = {"outcome": OK, "effects": [update("week", "w1", state="a")]}
    assert parse_reply(bare, RECORDS, multi=True).messages == ()


@pytest.mark.parametrize("member", ["status", "effects", "messages", "step", "failed"])
def test_the_outcome_cannot_carry_what_the_host_owns(member: str) -> None:
    raw = {"outcome": {"ok": True, member: 1}, "effects": []}
    with pytest.raises(ValueError, match="host owns"):
        parse_reply(raw, RECORDS, multi=True)


def test_effects_and_messages_share_one_limit_and_effect_ids_are_unique() -> None:
    many = [update("week", f"w{i}", state="a") for i in range(MAX_EFFECTS)]
    message = {"id": "m", "channel": "c", "payload": {"a": 1}}
    with pytest.raises(ValueError, match="effect limit"):
        parse_reply(
            reply(many, messages=[message]), RECORDS, multi=True, channels={"c"}
        )
    twice = [{**update("week", "w1", state="a"), "id": "x"}] * 1 + [
        {**update("entry", "e1", locked=True), "id": "x"}
    ]
    with pytest.raises(ValueError, match="share an id"):
        parse_reply(reply(twice), RECORDS, multi=True)


def test_profile_one_snapshot_succeeds_without_an_effect() -> None:
    body = {"outcome": OK, "effects": []}
    assert parse_reply(body, RECORDS, multi=False, snapshot=True).effects == ()
    assert parse_reply(body | {"messages": []}, RECORDS, multi=True).effects == ()
