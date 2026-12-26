from __future__ import annotations

import base64
import json
import sys
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import requests.adapters
import shapes
from databricks.sdk import WorkspaceClient
from databricks.sdk.config import Config
from databricks.sdk.credentials_provider import CliTokenSource
from databricks.sdk.errors import InvalidParameterValue, PermissionDenied
from databricks.sdk.oauth import HostMetadata, SessionCredentials, Token
from databricks.sdk.service import iam, jobs, postgres, workspace

Reply = tuple[int, dict[str, Any]]


def text_of(request: requests.PreparedRequest) -> str:
    body = request.body
    if isinstance(body, bytes):
        return body.decode()
    assert isinstance(body, str)
    return body


AMBIENT = (
    "DATABRICKS_HOST",
    "DATABRICKS_TOKEN",
    "DATABRICKS_CLIENT_ID",
    "DATABRICKS_CLIENT_SECRET",
    "DATABRICKS_AUTH_TYPE",
    "DATABRICKS_CONFIG_PROFILE",
    "DATABRICKS_CONFIG_FILE",
    "DATABRICKS_METADATA_SERVICE_URL",
    "DATABRICKS_DISCOVERY_URL",
    "DATABRICKS_ACCOUNT_ID",
    "DATABRICKS_WORKSPACE_ID",
)


class Wire:
    def __init__(self) -> None:
        self.routes: dict[
            tuple[str, str], Callable[[requests.PreparedRequest], Reply]
        ] = {}
        self.seen: list[requests.PreparedRequest] = []

    def serve(
        self,
        shape: shapes.Shape | None,
        *,
        method: str = "",
        path: str = "",
        status: int = 0,
        body: dict[str, Any] | None = None,
    ) -> None:
        use_method = method or (shape.method if shape else "")
        use_path = path or (shape.path if shape else "")
        reply = (
            status or (shape.status if shape else 200),
            body if body is not None else ((shape.body if shape else None) or {}),
        )
        self.routes[(use_method, use_path)] = lambda _request: reply

    def send(
        self, adapter: Any, request: requests.PreparedRequest, **_: Any
    ) -> requests.Response:
        self.seen.append(request)
        parts = urlsplit(request.url or "")
        handler = self.routes.get((request.method or "", parts.path))
        status, body = (
            handler(request)
            if handler
            else (404, {"error_code": "NOT_FOUND", "message": parts.path})
        )
        response = requests.Response()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        response.url = request.url or ""
        response.request = request
        return response

    def calls(self, path: str) -> list[requests.PreparedRequest]:
        return [r for r in self.seen if urlsplit(r.url or "").path == path]


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Iterator[Wire]:
    for name in AMBIENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", "/nonexistent")
    wire = Wire()
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter,
        "send",
        lambda adapter, request, **kw: wire.send(adapter, request, **kw),
    )
    yield wire


def person(wire: Wire) -> WorkspaceClient:
    wire.serve(shapes.HOST_METADATA)
    return WorkspaceClient(host=shapes.HOST, token=shapes.PERSON_TOKEN, auth_type="pat")


def app(wire: Wire) -> WorkspaceClient:
    wire.serve(shapes.HOST_METADATA)
    wire.serve(shapes.WELL_KNOWN)
    wire.serve(shapes.TOKEN_CLIENT_CREDENTIALS)
    return WorkspaceClient(
        host=shapes.HOST,
        client_id=shapes.CLIENT_ID,
        client_secret=shapes.CLIENT_SECRET,
        auth_type="oauth-m2m",
    )


def test_every_shape_names_a_source() -> None:
    entries = [
        value
        for value in vars(shapes).values()
        if isinstance(value, (shapes.Shape, shapes.Refusal))
    ]
    assert len(entries) >= 18
    for entry in entries:
        assert entry.source.startswith((
            "batten-",
            "https://docs.databricks.com/",
            "databricks-sdk 0.173.0",
        ))


def test_scim_me_of_a_person_parses_with_groups(wire: Wire) -> None:
    wire.serve(shapes.ME_PERSON)
    me = person(wire).current_user.me()
    assert me == iam.User.from_dict(shapes.ME_PERSON.body or {})
    assert me.user_name == "ada.example@example.test"
    assert me.active is True
    assert [group.display for group in me.groups or []] == [
        "approval-desk-users",
        "approval-desk-approvers",
    ]
    assert (
        wire.calls(shapes.ME_PERSON.path)[0].headers["Authorization"]
        == f"Bearer {shapes.PERSON_TOKEN}"
    )


def test_scim_me_of_a_service_principal_names_its_application_id(wire: Wire) -> None:
    wire.serve(shapes.ME_SERVICE_PRINCIPAL)
    me = app(wire).current_user.me()
    assert me.user_name == shapes.CLIENT_ID
    assert [group.display for group in me.groups or []] == ["approval-desk-users"]
    assert (
        wire.calls(shapes.ME_SERVICE_PRINCIPAL.path)[0].headers["Authorization"]
        == f"Bearer {shapes.APP_TOKEN}"
    )


def test_host_metadata_parses() -> None:
    parsed = HostMetadata.from_dict(shapes.HOST_METADATA.body or {})
    assert parsed.oidc_endpoint == shapes.ISSUER
    assert parsed.workspace_id == "7000000000000001"


def test_oauth_m2m_reads_the_well_known_document_and_the_token_answer(
    wire: Wire,
) -> None:
    wire.serve(shapes.ME_SERVICE_PRINCIPAL)
    client = app(wire)
    client.current_user.me()
    endpoints = client.config.oidc_endpoints
    assert endpoints is not None
    assert endpoints.token_endpoint == f"{shapes.ISSUER}/v1/token"
    assert endpoints.authorization_endpoint == f"{shapes.ISSUER}/v1/authorize"
    token_call = wire.calls(shapes.TOKEN_CLIENT_CREDENTIALS.path)[0]
    sent = parse_qs(text_of(token_call))
    assert sent["grant_type"] == ["client_credentials"]
    assert client.config.authenticate()["Authorization"] == f"Bearer {shapes.APP_TOKEN}"


def test_refresh_token_grant_gives_a_token_the_sdk_accepts(wire: Wire) -> None:
    wire.serve(shapes.TOKEN_REFRESH)
    credentials = SessionCredentials(
        token=Token(
            access_token="expired",
            refresh_token=shapes.REFRESH_TOKEN,
            token_type="Bearer",
        ),
        token_endpoint=f"{shapes.ISSUER}/v1/token",
        client_id="databricks-cli",
    )
    refreshed = credentials.refresh()
    assert refreshed.access_token == shapes.PERSON_TOKEN
    assert refreshed.refresh_token == shapes.REFRESH_TOKEN
    assert refreshed.token_type == "Bearer"
    assert refreshed.expiry is not None
    sent = parse_qs(text_of(wire.seen[-1]))
    assert sent["grant_type"] == ["refresh_token"]
    assert sent["refresh_token"] == [shapes.REFRESH_TOKEN]


def test_postgres_credentials_parse(wire: Wire) -> None:
    wire.serve(shapes.POSTGRES_CREDENTIALS)
    credential = person(wire).postgres.generate_database_credential(
        endpoint=shapes.ENDPOINT
    )
    assert credential == postgres.DatabaseCredential.from_dict(
        shapes.POSTGRES_CREDENTIALS.body or {}
    )
    assert credential.token == "database-credential-fabricated"
    assert credential.expire_time is not None
    assert (
        json.loads(text_of(wire.calls(shapes.POSTGRES_CREDENTIALS.path)[0]))
        == shapes.POSTGRES_CREDENTIALS.request
    )


def test_secrets_get_is_base64(wire: Wire) -> None:
    wire.serve(shapes.SECRETS_GET)
    response = person(wire).secrets.get_secret("approval-desk", "identity-key")
    assert response == workspace.GetSecretResponse.from_dict(
        shapes.SECRETS_GET.body or {}
    )
    assert base64.b64decode(response.value or "") == shapes.SECRETS_GET_DECODED
    query = parse_qs(urlsplit(wire.calls(shapes.SECRETS_GET.path)[0].url or "").query)
    assert query == {"scope": ["approval-desk"], "key": ["identity-key"]}


def test_jobs_shapes_parse(wire: Wire) -> None:
    for shape in (
        shapes.JOBS_CREATE,
        shapes.JOBS_GET,
        shapes.JOBS_RUN_NOW,
        shapes.JOBS_RUNS_GET_FAILED,
        shapes.JOBS_RUNS_GET_OUTPUT,
    ):
        wire.serve(shape)
    client = person(wire)

    settings = jobs.JobSettings.from_dict(shapes.JOB_SETTINGS)
    created = client.jobs.create(
        name=settings.name,
        run_as=settings.run_as,
        max_concurrent_runs=settings.max_concurrent_runs,
        tasks=settings.tasks,
        environments=settings.environments,
    )
    assert created.job_id == 4001
    assert (
        json.loads(text_of(wire.calls(shapes.JOBS_CREATE.path)[0]))
        == shapes.JOBS_CREATE.request
    )

    job = client.jobs.get(job_id=4001)
    assert job == jobs.Job.from_dict(shapes.JOBS_GET.body or {})
    task = (job.settings.tasks or [])[0] if job.settings else None
    assert task is not None
    assert task.max_retries == 0
    assert task.disable_auto_optimization is True

    started = client.jobs.run_now(
        job_id=4001,
        idempotency_token="run-key-fabricated",
        job_parameters={
            "run_key": "run-key-fabricated",
            "started_by": "ada.example@example.test",
        },
    )
    assert started.run_id == 5001

    run = client.jobs.get_run(run_id=5001)
    assert run == jobs.Run.from_dict(shapes.JOBS_RUNS_GET_FAILED.body or {})
    assert run.state is not None
    assert run.state.life_cycle_state == jobs.RunLifeCycleState.INTERNAL_ERROR
    assert run.state.result_state == jobs.RunResultState.FAILED
    assert run.state.state_message == shapes.RUN_STATE_MESSAGE
    assert shapes.LAUNCHER_REFUSAL not in (run.state.state_message or "")

    output = client.jobs.get_run_output(run_id=5002)
    assert output == jobs.RunOutput.from_dict(shapes.JOBS_RUNS_GET_OUTPUT.body or {})
    assert output.error == shapes.LAUNCHER_REFUSAL


def test_jobs_create_request_round_trips_through_the_sdk_settings() -> None:
    settings = jobs.JobSettings.from_dict(shapes.JOB_SETTINGS)
    assert settings.as_dict() == shapes.JOB_SETTINGS
    assert settings.tasks and settings.tasks[0].max_retries == 0
    assert settings.tasks[0].disable_auto_optimization is True


def test_succeeded_run_and_system_exit_output_parse() -> None:
    succeeded = jobs.Run.from_dict(shapes.JOBS_RUNS_GET_SUCCEEDED.body or {})
    assert (
        succeeded.state and succeeded.state.result_state == jobs.RunResultState.SUCCESS
    )
    assert succeeded.trigger == jobs.TriggerType.ONE_TIME
    output = jobs.RunOutput.from_dict(
        shapes.JOBS_RUNS_GET_OUTPUT_SYSTEM_EXIT.body or {}
    )
    assert output.error == "SystemExit: 0"


def test_recorded_run_as_refusal_is_raised_with_its_text(wire: Wire) -> None:
    wire.serve(
        None,
        method="POST",
        path=shapes.JOBS_CREATE.path,
        status=shapes.REFUSAL_RUN_AS.status,
        body=shapes.REFUSAL_RUN_AS.body,
    )
    with pytest.raises(InvalidParameterValue) as raised:
        person(wire).jobs.create(name="approval-desk-stamp")
    assert shapes.REFUSAL_RUN_AS.text in str(raised.value)
    assert "'servicePrincipal.user' role" in str(raised.value)


def test_recorded_manage_run_refusal_is_raised_with_its_text(wire: Wire) -> None:
    wire.serve(
        None,
        method="POST",
        path=shapes.JOBS_RUN_NOW.path,
        status=shapes.REFUSAL_MANAGE_RUN.status,
        body=shapes.REFUSAL_MANAGE_RUN.body,
    )
    with pytest.raises(PermissionDenied) as raised:
        person(wire).jobs.run_now(job_id=4001)
    assert shapes.REFUSAL_MANAGE_RUN.text in str(raised.value)


def test_metadata_service_answer_signs_the_sdk_in(wire: Wire) -> None:
    metadata_url = "http://127.0.0.1:9/token"
    wire.serve(shapes.METADATA_SERVICE, method="GET", path="/token")
    wire.serve(shapes.ME_SERVICE_PRINCIPAL)
    client = WorkspaceClient(
        config=Config(
            host=shapes.HOST,
            metadata_service_url=metadata_url,
            auth_type="metadata-service",
        )
    )
    assert client.current_user.me().user_name == shapes.CLIENT_ID
    asked = wire.calls("/token")[0]
    for name, value in shapes.METADATA_SERVICE_REQUEST_HEADERS.items():
        assert asked.headers[name] == value
    assert client.config.auth_type == "metadata-service"
    assert (
        wire.calls(shapes.ME_SERVICE_PRINCIPAL.path)[0].headers["Authorization"]
        == f"Bearer {shapes.APP_TOKEN}"
    )


def test_two_sign_in_methods_are_refused_with_the_recorded_text(wire: Wire) -> None:
    wire.serve(shapes.METADATA_SERVICE, method="GET", path="/token")
    wire.serve(shapes.WELL_KNOWN)
    with pytest.raises(
        ValueError, match="more than one authorization method configured"
    ) as raised:
        Config(
            host=shapes.HOST,
            metadata_service_url="http://127.0.0.1:9/token",
            client_id=shapes.CLIENT_ID,
            client_secret=shapes.CLIENT_SECRET,
        )
    assert "metadata-service" in str(raised.value)
    assert "oauth" in str(raised.value)
    assert shapes.SIGN_IN_CONFLICT.split(": ")[0] in str(raised.value)


def test_cli_token_output_parses_in_the_sdk_cli_token_source() -> None:
    printed = json.dumps(shapes.CLI_AUTH_TOKEN.body)
    source = CliTokenSource(
        cmd=[sys.executable, "-I", "-c", f"print({printed!r})"],
        token_type_field="token_type",
        access_token_field="access_token",
        expiry_field="expiry",
    )
    token = source.refresh()
    assert token.access_token == shapes.PERSON_TOKEN
    assert token.token_type == "Bearer"
    assert token.expiry is not None
