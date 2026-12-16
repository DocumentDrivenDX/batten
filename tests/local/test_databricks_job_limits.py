"""How long a job may take on the Databricks host: what it declares, under the operator's ceiling."""

from __future__ import annotations

from pathlib import Path

import pytest
from _loop_clock import Stalled
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._job import request_from, run_job
from test_databricks_jobs_deployment import JOBS, Log, build, identities


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def limited(timeout_ms: int | None, **operator: object) -> dict[str, object]:
    declared = {"id": "import", "function": "submit", "timeout_ms": timeout_ms}
    return {**JOBS, "jobs": [declared], **operator}


@pytest.mark.parametrize(
    ("jobs", "steps", "survived"),
    [
        (JOBS, (4.0, 2.0), [4.0]),  # five seconds declared
        (limited(None, max_seconds=600), (29.0, 2.0), [29.0]),  # none declared
        (limited(120_000), (29.0, 2.0), [29.0]),  # no ceiling
        (limited(120_000, max_seconds=600), (31.0, 88.0, 2.0), [31.0, 88.0]),
    ],
)
async def test_a_job_takes_the_time_it_declares_under_the_operators_ceiling(
    tmp_path: Path, jobs: object, steps: tuple[float, ...], survived: list[float]
) -> None:
    archive, directory, approval = build(tmp_path, jobs, identities())
    deployment = load(directory, archive, approval)
    provider = Stalled(*steps)
    request = request_from("submit", "{}", "k", "", "")
    outcome = await run_job(deployment, provider, Log(), request)
    assert (outcome.status, outcome.code) == ("uncertain", "timeout")
    assert provider.survived == survived


def test_more_than_the_operator_allows_is_refused_at_load(tmp_path: Path) -> None:
    jobs = limited(601_000, max_seconds=600)
    with pytest.raises(ValueError, match="submit declares 601 .* allows 600"):
        build(tmp_path, jobs, identities())


@pytest.mark.parametrize("ceiling", [29, 0, 60.5, "600", True, None])
def test_an_unusable_ceiling_is_refused(tmp_path: Path, ceiling: object) -> None:
    with pytest.raises(ValueError, match="unsupported jobs binding"):
        build(tmp_path, limited(None, max_seconds=ceiling), identities())
