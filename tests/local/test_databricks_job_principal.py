"""A job runs as the bound service principal or not at all (ADR-018): never as a person."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks import _job_command
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._job_principal import check_principal
from test_databricks_jobs_deployment import (
    AUDITED,
    JOBS,
    SP_ID,
    bound,
    build,
    cohort,
    identities,
)

__all__ = ["cohort"]

PERSON = "person@example.org"


@pytest.fixture
def argv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    archive, directory, approval = build(
        tmp_path, JOBS, identities(), AUDITED, mode="embedded"
    )
    monkeypatch.setenv("BATTEN_ENVIRONMENT_SHA256", approval)
    monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", "postgres:example/app")
    monkeypatch.setenv("BATTEN_AUDIT_DIRECTORY", str(tmp_path / "audit"))
    return [str(archive), str(directory), "--function", "submit", "--run-id", "1"]


def unreachable() -> str:
    raise OSError("https://workspace.example.org refused dapi-fabricated")


def misconfigured() -> str:
    raise ValueError(
        "default auth: cannot configure: host=https://workspace.example.org,"
        " token=dapi-fabricated"
    )


@pytest.mark.parametrize(
    "signed_in,message",
    [
        (lambda: PERSON, "does not run as the bound service principal"),
        (lambda: "ffffffff-1111-2222-3333-444455556666", "does not run as"),
        (lambda: "", "does not run as"),
        (unreachable, "did not say who this job runs as"),
        (misconfigured, "did not say who this job runs as"),
    ],
)
def test_a_process_that_is_not_the_principal_is_refused_before_any_effect(
    argv: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signed_in: Callable[[], str],
    message: str,
) -> None:
    def opened(*_: object) -> None:
        pytest.fail("the job reached the database")

    monkeypatch.setattr(_job_command, "workspace_user", signed_in)
    monkeypatch.setattr(_job_command, "connection_for", opened)
    assert command.job_command(argv, bound) == 2
    printed = capsys.readouterr()
    assert message in printed.err and printed.out == ""
    for private in (PERSON, "dapi", "workspace.example.org"):
        assert private not in printed.err
    assert not (tmp_path / "audit").exists()


async def test_the_bound_principal_passes_in_either_case(tmp_path: Path) -> None:
    archive, directory, approval = build(tmp_path, JOBS, identities())
    deployment: Deployment = load(directory, archive, approval)
    assert deployment.jobs is not None
    await check_principal(deployment.jobs, SP_ID.upper)


def test_a_missing_sdk_is_named(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "databricks.sdk", None)
    assert command.job_command(argv, bound) == 2
    assert "databricks-sdk is needed" in capsys.readouterr().err
