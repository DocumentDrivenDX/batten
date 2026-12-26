from __future__ import annotations

import base64
import json
import stat
from types import SimpleNamespace as NS
from typing import Any, cast

import pytest
import shapes
import shapes_jobs
from batten.hosting.databricks import _signin, _workspace_me
from batten.hosting.databricks._job_principal import check_principal, workspace_user
from batten.jobs import JobSpec
from batten.jobs.databricks import DatabricksJobs, SdkFactories
from batten.lakebase._credentials import workspace_generate
from batten.secrets.databricks import DatabricksScopeSource
from batten.umf_postgres.local.provision import create_login_role
from psycopg import Connection
from wire import Wire, person, sdk, text_of


def sign_in(monkeypatch: pytest.MonkeyPatch, token: str) -> None:
    monkeypatch.setenv("DATABRICKS_HOST", shapes.HOST)
    monkeypatch.setenv("DATABRICKS_TOKEN", token)


async def test_batten_reads_a_person_from_the_me_shape(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_workspace_me, "_OPENER", wire)
    wire.serve(shapes.ME_PERSON)
    verified = await _workspace_me.WorkspaceMe(
        "workspace.example.test", require_active=True
    )(shapes.PERSON_TOKEN)
    assert verified == (
        "2001",
        "ada.example@example.test",
        {"1001": "approval-desk-users", "1002": "approval-desk-approvers"},
    )
    assert (
        wire.calls(shapes.ME_PERSON.path)[0].get_header("Authorization")
        == f"Bearer {shapes.PERSON_TOKEN}"
    )


async def test_batten_reads_a_service_principal_from_the_me_shape(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_workspace_me, "_OPENER", wire)
    wire.serve(shapes.ME_SERVICE_PRINCIPAL)
    verified = await _workspace_me.WorkspaceMe("workspace.example.test")(
        shapes.APP_TOKEN
    )
    assert verified is not None
    assert verified[1] == shapes.CLIENT_ID


async def test_batten_checks_the_job_principal_with_the_me_shapes(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan: Any = NS(run_as=f"service-principal:{shapes.CLIENT_ID}")
    wire.serve(shapes.HOST_METADATA)
    wire.serve(shapes.ME_SERVICE_PRINCIPAL)
    sign_in(monkeypatch, shapes.APP_TOKEN)
    await check_principal(plan, workspace_user)
    wire.serve(shapes.ME_PERSON)
    sign_in(monkeypatch, shapes.PERSON_TOKEN)
    with pytest.raises(ValueError, match="does not run as the bound service principal"):
        await check_principal(plan, workspace_user)


def test_batten_takes_the_database_credential_from_its_shape(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire.serve(shapes.HOST_METADATA)
    wire.serve(shapes.POSTGRES_CREDENTIALS)
    sign_in(monkeypatch, shapes.APP_TOKEN)
    assert workspace_generate(shapes.ENDPOINT) == "database-credential-fabricated"


async def test_batten_reads_a_secret_from_the_get_shape(wire: Wire) -> None:
    wire.serve(shapes.SECRETS_GET)
    client = person(wire)

    def get(scope: str, key: str) -> str | None:
        return base64.b64decode(
            client.secrets.get_secret(scope, key).value or ""
        ).decode()

    source = DatabricksScopeSource("approval-desk", get)
    assert await source.read("identity-key") == shapes.SECRETS_GET_DECODED.decode()


async def test_batten_starts_a_job_and_reads_the_failed_run_shape(wire: Wire) -> None:
    for shape in (
        shapes_jobs.JOBS_LIST,
        shapes_jobs.JOBS_RUN_NOW,
        shapes_jobs.JOBS_RUNS_GET_FAILED,
    ):
        wire.serve(shape)
    backend = DatabricksJobs(
        person(wire).jobs,
        SdkFactories(sdk.jobs, lambda name, function: None),
        "approval-desk",
        [JobSpec("stamp", "run-stamp")],
    )
    record = await backend.start(
        JobSpec("stamp", "run-stamp"),
        "run-key-fabricated",
        {},
        "ada.example@example.test",
    )
    assert record.run_id == "5001"
    assert record.state == "failed"
    assert record.code == "platform_error"
    assert record.run_key == "run-key-fabricated"
    sent = json.loads(text_of(wire.calls(shapes_jobs.JOBS_RUN_NOW.path)[0]))
    assert sent["job_id"] == 4001
    assert {"idempotency_token", "job_parameters"} <= set(sent)


async def test_batten_reads_the_succeeded_run_shape(wire: Wire) -> None:
    for shape in (shapes_jobs.JOBS_LIST, shapes_jobs.JOBS_RUNS_GET_SUCCEEDED):
        wire.serve(shape)
    backend = DatabricksJobs(
        person(wire).jobs,
        SdkFactories(sdk.jobs, lambda name, function: None),
        "approval-desk",
        [JobSpec("stamp", "run-stamp")],
    )
    record = await backend.get("stamp", "5003")
    assert record is not None
    assert record.state == "succeeded"
    assert record.run_key == "run-key-fabricated"
    assert record.started_by == "ada.example@example.test"


def test_batten_takes_the_cli_token_from_the_printed_shape(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "databricks"
    printed = json.dumps(shapes.CLI_AUTH_TOKEN.body)
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$*" != "auth token --profile example --output json" ]; then exit 2; fi\n'
        f"printf '%s' '{printed}'\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    assert _signin.cli_token("example") == shapes.PERSON_TOKEN


class Recorder:
    def __init__(self) -> None:
        self.statements: list[tuple[str, Any]] = []

    def execute(self, statement: Any, params: Any = None) -> None:
        text = statement if isinstance(statement, str) else statement.as_string()
        self.statements.append((text, params))


def test_batten_makes_the_login_role_with_the_recorded_call() -> None:
    db = Recorder()
    create_login_role(
        cast("Connection[Any]", db), shapes.CLIENT_ID, "databricks_postgres"
    )
    assert (shapes.ROLE_CREATE_SQL, (shapes.CLIENT_ID,)) in db.statements
    assert shapes.ROLE_CREATE.request == {
        "name": shapes.CLIENT_ID,
        "kind": "SERVICE_PRINCIPAL",
    }
    assert shapes.ROLE_CREATE.body is not None
    assert shapes.ROLE_CREATE.body["answer"] == "Role created successfully."
    attributes = shapes.ROLE_CREATE.body["attributes"]
    assert attributes["rolcanlogin"] is True
    assert [name for name, on in attributes.items() if on] == ["rolcanlogin"]
    assert shapes.ROLE_CREATE.body["memberships"] == []
