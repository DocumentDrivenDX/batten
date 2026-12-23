"""Set-selecting effects (`umf.actions.sets/1`): what a worker reply may ask for."""

from __future__ import annotations

import shutil
from typing import Any

import pytest
from batten.umf_postgres.local._effects import parse_reply

RECORDS: dict[str, dict[str, Any]] = {
    "entry": {
        "id": "entry",
        "key": "id",
        "fields": ["id", "week", "locked"],
        "indexed": ["week"],
    }
}
WEEK = {"eq": ["week", "w1"]}


def lock(**extra: Any) -> dict[str, Any]:
    return {
        "record": "entry",
        "kind": "set",
        "where": WEEK,
        "limit": 8,
        "values": {"locked": True},
        **extra,
    }


def accepted(*effects: dict[str, Any], multi: bool = True) -> int:
    body = {"outcome": {"ok": True}, "effects": list(effects), "messages": []}
    return len(parse_reply(body, RECORDS, multi=multi).effects)


def test_set_assert_and_delete_by_where_are_accepted_with_an_id_and_expect() -> None:
    check = {
        "record": "entry",
        "kind": "assert",
        "where": {"and": [WEEK, {"eq": ["locked", True]}]},
        "limit": 8,
        "expect": {"min": 2, "max": 2},
    }
    drop = {
        "record": "entry",
        "kind": "delete",
        "where": {"in": ["id", ["a", "b"]]},
        "limit": 2,
    }
    assert accepted(lock(id="lock", expect={"min": 1}), check, drop) == 3


def test_profile_one_has_no_selectors() -> None:
    with pytest.raises(ValueError):
        accepted(lock(), multi=False)


@pytest.mark.parametrize(
    "change",
    [
        {
            "where": {"eq": ["locked", False]}
        },  # no access term on the key or an indexed field
        {
            "where": {"or": [WEEK, {"eq": ["id", "e1"]}]}
        },  # a term in only one branch is not enough
        {"where": {"gt": ["week", "w0"]}},  # a range alone does not qualify
        {"where": {"eq": ["nope", 1]}},
        {"where": {"like": ["week", "w%"]}},
        {"limit": 0},
        {"limit": 10_000},
        {"limit": True},
        {"on_limit": "step", "kind": "assert"},
        {"on_limit": "step", "limit": 2, "expect": {"min": 3}},
        {"on_limit": "go"},
        {"expect": {"min": 3, "max": 1}},
        {"expect": {"min": -1}},
        {"expect": {}},
        {"values": {"id": "x"}},  # the key is not assignable
        {"values": {"other": 1}},
        {"id": "bad id"},
        {
            "where": {"eq": ["week", {"input": "w"}]}
        },  # values arrive resolved, not as inputs
    ],
)
def test_malformed_selectors_are_refused_whole(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        accepted(lock(**change))


def test_an_assert_needs_expect_and_a_budget_that_reaches_it() -> None:
    base = {"record": "entry", "kind": "assert", "where": WEEK}
    with pytest.raises(ValueError, match="needs expect"):
        accepted({**base, "limit": 8})
    with pytest.raises(ValueError, match="reach"):
        accepted({**base, "limit": 1, "expect": {"max": 2}})
    assert accepted({**base, "limit": 2, "expect": {"max": 2}}) == 1


def test_a_predicate_is_bounded() -> None:
    deep: dict[str, Any] = WEEK
    for _ in range(9):
        deep = {"and": [deep]}
    with pytest.raises(ValueError, match="too large"):
        accepted(lock(where=deep))
    with pytest.raises(ValueError):
        accepted(lock(where={"in": ["week", [str(n) for n in range(65)]]}))


@pytest.mark.skipif(shutil.which("node") is None, reason="needs a Node executable")
def test_the_executor_declares_what_it_guarantees(tmp_path: Any) -> None:
    from batten.umf_postgres.local.app_worker import MULTI_FORMAT, AppWorkerPostgres
    from batten.umf_postgres.local.prepared import PreparedCommand

    value = {
        "format": MULTI_FORMAT,
        "records": list(RECORDS.values()),
        "operations": [],
    }
    capabilities = AppWorkerPostgres(
        tmp_path,
        PreparedCommand("0" * 64, value),
        tmp_path,
        tmp_path,
        allow_ungated_network=True,
    ).executor_capabilities()
    assert capabilities["protocol"] == "umf.actions.tx/2"
    assert (capabilities["isolation"], capabilities["supports_step"]) == (
        "serializable",
        True,
    )
    assert capabilities["profiles"] == ["umf.actions.tx/2", "umf.actions.sets/1"]
    assert {
        "retention_ms",
        "future_skew_ms",
        "evaluation",
        "predicate_protection",
    } <= set(capabilities)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs a Node executable")
def test_a_profile_1_executor_declares_no_tx2_guarantees(tmp_path: Any) -> None:
    from batten.umf_postgres.local.app_worker import AppWorkerPostgres
    from batten.umf_postgres.local.prepared import PreparedCommand

    value = {
        "format": "umf.app.local-postgres/1",
        "records": list(RECORDS.values()),
        "operations": [],
    }
    capabilities = AppWorkerPostgres(
        tmp_path,
        PreparedCommand("0" * 64, value),
        tmp_path,
        tmp_path,
        allow_ungated_network=True,
    ).executor_capabilities()
    assert capabilities == {
        "protocol": None,
        "isolation": "serializable",
        "evaluation": "external-snapshot",
        "profiles": [],
        "supports_step": False,
    }
