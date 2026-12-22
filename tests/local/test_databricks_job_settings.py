"""A Databricks job gets its approved settings as task parameters: serverless compute sets no
environment variables."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks import _job_command, _job_settings
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._job_settings import NAMES, apply, for_definition
from batten.lakebase import LakebaseError, LakebasePin
from test_databricks_jobs_deployment import JOBS, SP, SP_ID, build, cohort, identities

__all__ = ["cohort"]  # the fixture pins the installed versions here too
APPROVED = "BATTEN_ENVIRONMENT_SHA256"


@pytest.fixture(autouse=True)
def environ(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A process environment with nothing set, as on serverless compute."""
    found: dict[str, str] = {}
    monkeypatch.setattr(_job_settings.os, "environ", found)
    return found


def settings(environ: dict[str, str]) -> dict[str, str]:
    """Without what pytest adds of its own."""
    return {name: value for name, value in environ.items() if name in NAMES}


def test_the_printed_parameters_are_all_the_job_needs(
    tmp_path: Path, environ: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, directory, approval = build(tmp_path, JOBS, identities())
    environ[APPROVED] = approval
    given = for_definition(
        load(directory, archive, approval),
        [f"BATTEN_AUDIT_DIRECTORY={tmp_path / 'audit'}"],
    )
    environ.clear()
    reached: list[str] = []
    monkeypatch.setattr(_job_command, "workspace_user", lambda: SP_ID)
    monkeypatch.setattr(_job_command, "connection_for", lambda *_: "connection")

    async def execute(
        _admitted: object, database: str, audit: Path, *_: Any, **__: Any
    ) -> int:
        reached.extend([database, audit.name])
        return 0

    monkeypatch.setattr(_job_command, "execute_job", execute)
    run = [str(archive), str(directory), "--function", "submit", "--run-id", "1"]
    assert command.job_command(run) == 2 and reached == []
    assert command.job_command([*run, *given]) == 0
    assert reached == ["connection", "audit"]


def test_a_lakebase_deployment_names_its_endpoint_and_principal(
    environ: dict[str, str],
) -> None:
    environ[APPROVED] = "a" * 64
    deployment = SimpleNamespace(
        jobs=SimpleNamespace(run_as=SP),
        resource="postgres:example/app",
        data=SimpleNamespace(pin=LakebasePin("db.example.org", "app", "projects/p/e")),
    )
    assert for_definition(cast(Any, deployment), ["PGPORT=5433"]) == [
        "--setting=BATTEN_AUDIT_DIRECTORY=/tmp/batten-audit",
        f"--setting={APPROVED}={'a' * 64}",
        "--setting=BATTEN_POSTGRES_RESOURCE=postgres:example/app",
        f"--setting=DATABRICKS_CLIENT_ID={SP_ID}",
        "--setting=ENDPOINT_NAME=projects/p/e",
        "--setting=PGDATABASE=app",
        "--setting=PGHOST=db.example.org",
        "--setting=PGPORT=5433",
        f"--setting=PGUSER={SP_ID}",
    ]


@pytest.mark.parametrize(
    "item",
    [
        "BATTEN_DATABASE_URL=postgresql://u:fabricated-secret@db.example.org/app",
        "BATTEN_LEDGER_KEY=fabricated-secret",
        "BATTEN_OTLP_HEADERS=authorization=fabricated-secret",
        "PGPASSWORD=fabricated-secret",
        "PGHOST",
        "PGHOST=",
    ],
)
def test_a_secret_or_an_empty_setting_is_refused_without_its_value(
    item: str, environ: dict[str, str]
) -> None:
    with pytest.raises(ValueError) as refused:
        apply([item])
    assert "fabricated-secret" not in str(refused.value) and settings(environ) == {}


def test_the_compute_and_the_job_must_agree(environ: dict[str, str]) -> None:
    environ["PGHOST"] = "db.example.org"
    apply(["PGHOST=db.example.org", "PGPORT=5432"])
    assert settings(environ) == {"PGHOST": "db.example.org", "PGPORT": "5432"}
    with pytest.raises(ValueError, match="PGHOST differs"):
        apply(["PGHOST=other.example.org"])
    with pytest.raises(ValueError, match="needs one value"):
        apply(["PGPORT=1", "PGPORT=2"])


async def test_a_command_runs_where_an_event_loop_is_already_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As in a Databricks wheel task."""

    async def nothing() -> int:
        return 3

    monkeypatch.setattr(command, "job_command", lambda _argv: asyncio.run(nothing()))
    monkeypatch.setattr(sys, "argv", ["batten-databricks", "job"])
    with pytest.raises(SystemExit) as left:
        command.main()
    assert left.value.code == 3


@pytest.mark.parametrize("code", [0, 2])
def test_only_a_failure_leaves_the_command_through_an_exit(
    code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(command, "job_command", lambda _argv: code)
    monkeypatch.setattr(sys, "argv", ["batten-databricks", "job"])
    if code == 0:
        command.main()
        return
    with pytest.raises(SystemExit) as left:
        command.main()
    assert left.value.code == code


def test_a_missing_database_login_is_a_code_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(_argv: list[str]) -> int:
        raise LakebaseError

    monkeypatch.setattr(command, "stores_migrate_command", refused)
    monkeypatch.setattr(sys, "argv", ["batten-databricks", "stores-migrate"])
    with pytest.raises(SystemExit) as left:
        command.main()
    assert left.value.code == 2
    assert capsys.readouterr().err == "stores-migrate refused: credential_unavailable\n"
