"""SD-010 slice 5: the desk's evaluation cases pass on the replayed, fabricated cassette.

The replay matches each recorded request exactly (Tether's `ReplayModel`), so a change to the
declaration, a tool description, a state prompt or the desk's data shows up here as a
mismatch; re-record with `tests/agent/desk_evals.py` when the change is meant."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from approval_desk.agent import AGENT, evaluation_cases, evaluation_cassette
from batten.tether import EvalError, Expect, parse_cases
from desk_evals import run_desk_cases
from tether.client.testing import replay_model

pytestmark = pytest.mark.integration


async def test_the_desk_cases_pass_on_the_cassette_and_live_cases_are_skipped(
    tmp_path: Path,
) -> None:
    results = await run_desk_cases(tmp_path, replay_model(evaluation_cassette()))
    assert {r.case: r.outcome for r in results} == {
        "nothing-waits": "passed",
        "a-request-waits": "passed",
        "decide-asks-first": "passed",
        "a-closed-session": "passed",
        "explains-the-desk": "skipped",
    }, results


async def test_the_refusal_and_forbidden_text_checks_fail_on_the_same_cassette(
    tmp_path: Path,
) -> None:
    wrong = {
        "nothing-waits": Expect(
            called=("list",), refused={"list": "x.batten.denied"}
        ),  # the tool ran
        "a-request-waits": Expect(called=("list",), reply_not_contains=("laptop",)),
        "a-closed-session": Expect(
            called=("list",), refused={"list": "x.batten.permission_unbound"}
        ),  # refused for another reason
    }
    cases = [
        replace(c, expect=wrong.get(c.id, c.expect))
        for c in parse_cases(evaluation_cases())
    ]
    results = await run_desk_cases(tmp_path, replay_model(evaluation_cassette()), cases)
    assert {r.case: r.failures for r in results if r.outcome == "failed"} == {
        "nothing-waits": ("list was not refused x.batten.denied",),
        "a-request-waits": ("reply contains a forbidden text",),
        "a-closed-session": ("list was not refused x.batten.permission_unbound",),
    }


def test_the_declaration_names_the_case_file_and_the_cases_parse() -> None:
    assert AGENT["evals"] == "agent-evals.jsonl"
    assert [c.model for c in parse_cases(evaluation_cases())].count("live") == 1
    with pytest.raises(EvalError):
        parse_cases('{"id": "x"}')
