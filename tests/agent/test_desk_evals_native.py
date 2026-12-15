"""SD-010 slice 5: the desk's evaluation cases pass on the replayed, fabricated cassette.

The replay matches each recorded request exactly (Tether's `ReplayModel`), so a change to the
declaration, a tool description, a state prompt or the desk's data shows up here as a
mismatch; re-record with `tests/agent/desk_evals.py` when the change is meant."""

from __future__ import annotations

from pathlib import Path

import pytest
from approval_desk.agent import AGENT, evaluation_cases, evaluation_cassette
from batten.tether import EvalError, parse_cases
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
        "explains-the-desk": "skipped",
    }, results


def test_the_declaration_names_the_case_file_and_the_cases_parse() -> None:
    assert AGENT["evals"] == "agent-evals.jsonl"
    assert [c.model for c in parse_cases(evaluation_cases())].count("live") == 1
    with pytest.raises(EvalError):
        parse_cases('{"id": "x"}')
