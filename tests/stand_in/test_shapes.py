from __future__ import annotations

import base64
import json
import sys
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import shapes
import shapes_jobs
from wire import Wire, app, person, sdk, text_of

Reply = tuple[int, dict[str, Any]]


def every_shape() -> dict[str, shapes.Shape | shapes.Refusal]:
    return {
        name: value
        for name, value in {**vars(shapes), **vars(shapes_jobs)}.items()
        if isinstance(value, (shapes.Shape, shapes.Refusal))
    }


RECORDED = {
    "POSTGRES_CREDENTIALS",
    "JOBS_GET",
    "JOBS_RUNS_GET_FAILED",
    "JOBS_RUNS_GET_SUCCEEDED",
    "JOBS_RUNS_GET_OUTPUT",
    "REFUSAL_RUN_AS",
    "REFUSAL_MANAGE_RUN",
    "METADATA_SERVICE",
    "ROLE_CREATE",
}


def test_only_the_shapes_with_a_recorded_answer_claim_one() -> None:
    entries = every_shape()
    assert {name for name, entry in entries.items() if entry.recorded} == RECORDED
    for name, entry in entries.items():
        if entry.recorded:
            assert entry.recorded_part, name
            assert entry.source.startswith("record titled '"), name
        else:
            assert entry.source.startswith("unrecorded: "), name


def test_no_source_names_a_file_or_a_path() -> None:
    sources = [entry.source for entry in every_shape().values()]
    sources.append(shapes.SIGN_IN_CONFLICT_SOURCE)
    for source in sources:
        assert "/tmp" not in source and ".md" not in source and "loom" not in source
    assert any("https://docs.databricks.com/" in source for source in sources)


def test_scim_me_of_a_person_parses_with_groups(wire: Wire) -> None:
    wire.serve(shapes.ME_PERSON)
    me = person(wire).current_user.me()
    assert me == sdk.iam.User.from_dict(shapes.ME_PERSON.body or {})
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
    parsed = sdk.HostMetadata.from_dict(shapes.HOST_METADATA.body or {})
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
    credentials = sdk.SessionCredentials(
        token=sdk.Token(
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
    assert credential == sdk.postgres.DatabaseCredential.from_dict(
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
    assert response == sdk.workspace.GetSecretResponse.from_dict(
        shapes.SECRETS_GET.body or {}
    )
    assert base64.b64decode(response.value or "") == shapes.SECRETS_GET_DECODED
    query = parse_qs(urlsplit(wire.calls(shapes.SECRETS_GET.path)[0].url or "").query)
    assert query == {"scope": ["approval-desk"], "key": ["identity-key"]}


def test_jobs_shapes_parse(wire: Wire) -> None:
    for shape in (
        shapes_jobs.JOBS_CREATE,
        shapes_jobs.JOBS_GET,
        shapes_jobs.JOBS_RUN_NOW,
        shapes_jobs.JOBS_RUNS_GET_FAILED,
        shapes_jobs.JOBS_RUNS_GET_OUTPUT,
    ):
        wire.serve(shape)
    client = person(wire)

    settings = sdk.jobs.JobSettings.from_dict(shapes_jobs.JOB_SETTINGS)
    created = client.jobs.create(
        name=settings.name,
        run_as=settings.run_as,
        max_concurrent_runs=settings.max_concurrent_runs,
        tasks=settings.tasks,
        environments=settings.environments,
    )
    assert created.job_id == 4001
    assert (
        json.loads(text_of(wire.calls(shapes_jobs.JOBS_CREATE.path)[0]))
        == shapes_jobs.JOBS_CREATE.request
    )

    job = client.jobs.get(job_id=4001)
    assert job == sdk.jobs.Job.from_dict(shapes_jobs.JOBS_GET.body or {})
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
    assert run == sdk.jobs.Run.from_dict(shapes_jobs.JOBS_RUNS_GET_FAILED.body or {})
    assert run.state is not None
    assert run.state.life_cycle_state == sdk.jobs.RunLifeCycleState.INTERNAL_ERROR
    assert run.state.result_state == sdk.jobs.RunResultState.FAILED
    assert run.state.state_message == shapes.RUN_STATE_MESSAGE
    assert shapes.LAUNCHER_REFUSAL not in (run.state.state_message or "")

    output = client.jobs.get_run_output(run_id=5002)
    assert output == sdk.jobs.RunOutput.from_dict(
        shapes_jobs.JOBS_RUNS_GET_OUTPUT.body or {}
    )
    assert output.error == shapes.LAUNCHER_REFUSAL


def test_jobs_create_request_round_trips_through_the_sdk_settings() -> None:
    settings = sdk.jobs.JobSettings.from_dict(shapes_jobs.JOB_SETTINGS)
    assert settings.as_dict() == shapes_jobs.JOB_SETTINGS
    assert settings.tasks and settings.tasks[0].max_retries == 0
    assert settings.tasks[0].disable_auto_optimization is True


def test_succeeded_run_and_system_exit_output_parse() -> None:
    succeeded = sdk.jobs.Run.from_dict(shapes_jobs.JOBS_RUNS_GET_SUCCEEDED.body or {})
    assert (
        succeeded.state
        and succeeded.state.result_state == sdk.jobs.RunResultState.SUCCESS
    )
    assert succeeded.trigger == sdk.jobs.TriggerType.ONE_TIME
    output = sdk.jobs.RunOutput.from_dict(
        shapes_jobs.JOBS_RUNS_GET_OUTPUT_SYSTEM_EXIT.body or {}
    )
    assert output.error == "SystemExit: 0"


def test_recorded_run_as_refusal_is_raised_with_its_text(wire: Wire) -> None:
    wire.serve(
        None,
        method="POST",
        path=shapes_jobs.JOBS_CREATE.path,
        status=shapes_jobs.REFUSAL_RUN_AS.status,
        body=shapes_jobs.REFUSAL_RUN_AS.body,
    )
    with pytest.raises(sdk.InvalidParameterValue) as raised:
        person(wire).jobs.create(name="approval-desk-stamp")
    assert shapes_jobs.REFUSAL_RUN_AS.text in str(raised.value)
    assert "'servicePrincipal.user' role" in str(raised.value)


def test_recorded_manage_run_refusal_is_raised_with_its_text(wire: Wire) -> None:
    wire.serve(
        None,
        method="POST",
        path=shapes_jobs.JOBS_RUN_NOW.path,
        status=shapes_jobs.REFUSAL_MANAGE_RUN.status,
        body=shapes_jobs.REFUSAL_MANAGE_RUN.body,
    )
    with pytest.raises(sdk.PermissionDenied) as raised:
        person(wire).jobs.run_now(job_id=4001)
    assert shapes_jobs.REFUSAL_MANAGE_RUN.text in str(raised.value)


def test_metadata_service_answer_signs_the_sdk_in(wire: Wire) -> None:
    metadata_url = "http://127.0.0.1:9/"
    wire.serve(shapes.METADATA_SERVICE)
    wire.serve(shapes.ME_SERVICE_PRINCIPAL)
    client = sdk.WorkspaceClient(
        config=sdk.Config(
            host=shapes.HOST,
            metadata_service_url=metadata_url,
            auth_type="metadata-service",
        )
    )
    assert client.current_user.me().user_name == shapes.CLIENT_ID
    asked = wire.calls(shapes.METADATA_SERVICE.path)[0]
    for name, value in shapes.METADATA_SERVICE_REQUEST_HEADERS.items():
        assert asked.headers[name] == value
    assert client.config.auth_type == "metadata-service"
    assert (
        wire.calls(shapes.ME_SERVICE_PRINCIPAL.path)[0].headers["Authorization"]
        == f"Bearer {shapes.APP_TOKEN}"
    )


def test_two_sign_in_methods_are_refused_with_the_recorded_text(wire: Wire) -> None:
    wire.serve(shapes.METADATA_SERVICE)
    wire.serve(shapes.WELL_KNOWN)
    with pytest.raises(
        ValueError, match="more than one authorization method configured"
    ) as raised:
        sdk.Config(
            host=shapes.HOST,
            metadata_service_url="http://127.0.0.1:9/",
            client_id=shapes.CLIENT_ID,
            client_secret=shapes.CLIENT_SECRET,
        )
    assert "metadata-service" in str(raised.value)
    assert "oauth" in str(raised.value)
    assert shapes.SIGN_IN_CONFLICT.split(": ")[0] in str(raised.value)


def test_cli_token_output_parses_in_the_sdk_cli_token_source() -> None:
    printed = json.dumps(shapes.CLI_AUTH_TOKEN.body)
    source = sdk.CliTokenSource(
        cmd=[sys.executable, "-I", "-c", f"print({printed!r})"],
        token_type_field="token_type",
        access_token_field="access_token",
        expiry_field="expiry",
    )
    token = source.refresh()
    assert token.access_token == shapes.PERSON_TOKEN
    assert token.token_type == "Bearer"
    assert token.expiry is not None


def lost(sent: Any, kept: Any, where: str = "") -> list[str]:
    if isinstance(sent, dict) and isinstance(kept, dict):
        found = [f"{where}/{key}" for key in sent if key not in kept]
        for key in sent:
            if key in kept:
                found += lost(sent[key], kept[key], f"{where}/{key}")
        return found
    if isinstance(sent, list) and isinstance(kept, list):
        found = []
        for index, (one, other) in enumerate(zip(sent, kept, strict=False)):
            found += lost(one, other, f"{where}[{index}]")
        return found
    return []


SDK_CLASSES: list[tuple[str, Any, str]] = [
    ("ME_PERSON", shapes.ME_PERSON.body, "iam.User"),
    ("ME_SERVICE_PRINCIPAL", shapes.ME_SERVICE_PRINCIPAL.body, "iam.User"),
    ("HOST_METADATA", shapes.HOST_METADATA.body, "HostMetadata"),
    (
        "POSTGRES_CREDENTIALS",
        shapes.POSTGRES_CREDENTIALS.body,
        "postgres.DatabaseCredential",
    ),
    ("SECRETS_GET", shapes.SECRETS_GET.body, "workspace.GetSecretResponse"),
    ("JOBS_CREATE request", shapes_jobs.JOBS_CREATE.request, "jobs.JobSettings"),
    ("JOBS_CREATE", shapes_jobs.JOBS_CREATE.body, "jobs.CreateResponse"),
    ("JOBS_GET", shapes_jobs.JOBS_GET.body, "jobs.Job"),
    ("JOBS_LIST", shapes_jobs.JOBS_LIST.body, "jobs.ListJobsResponse"),
    ("JOBS_RUN_NOW", shapes_jobs.JOBS_RUN_NOW.body, "jobs.RunNowResponse"),
    ("JOBS_RUNS_GET_FAILED", shapes_jobs.JOBS_RUNS_GET_FAILED.body, "jobs.Run"),
    ("JOBS_RUNS_GET_SUCCEEDED", shapes_jobs.JOBS_RUNS_GET_SUCCEEDED.body, "jobs.Run"),
    ("JOBS_RUNS_GET_OUTPUT", shapes_jobs.JOBS_RUNS_GET_OUTPUT.body, "jobs.RunOutput"),
    (
        "JOBS_RUNS_GET_OUTPUT_SYSTEM_EXIT",
        shapes_jobs.JOBS_RUNS_GET_OUTPUT_SYSTEM_EXIT.body,
        "jobs.RunOutput",
    ),
]

STANDARD_KEYS: list[tuple[str, Any, set[str]]] = [
    (
        "WELL_KNOWN",
        shapes.WELL_KNOWN.body,
        {
            "issuer",
            "authorization_endpoint",
            "token_endpoint",
            "jwks_uri",
            "response_types_supported",
            "grant_types_supported",
            "token_endpoint_auth_methods_supported",
            "code_challenge_methods_supported",
            "scopes_supported",
        },
    ),
    (
        "TOKEN_CLIENT_CREDENTIALS",
        shapes.TOKEN_CLIENT_CREDENTIALS.body,
        {"access_token", "token_type", "expires_in", "scope"},
    ),
    (
        "TOKEN_REFRESH",
        shapes.TOKEN_REFRESH.body,
        {"access_token", "token_type", "expires_in", "refresh_token", "scope"},
    ),
    (
        "METADATA_SERVICE",
        shapes.METADATA_SERVICE.body,
        {"access_token", "token_type", "expires_on"},
    ),
    (
        "CLI_AUTH_TOKEN",
        shapes.CLI_AUTH_TOKEN.body,
        {"access_token", "token_type", "expiry"},
    ),
]


@pytest.mark.parametrize(
    ("name", "body", "cls"), SDK_CLASSES, ids=[c[0] for c in SDK_CLASSES]
)
def test_the_sdk_class_keeps_every_key_of_the_shape(
    name: str, body: Any, cls: str
) -> None:
    module, _, leaf = cls.rpartition(".")
    found = getattr(getattr(sdk, module), leaf) if module else getattr(sdk, leaf)
    assert lost(body, found.from_dict(body).as_dict()) == [], name


@pytest.mark.parametrize(
    ("name", "body", "known"), STANDARD_KEYS, ids=[c[0] for c in STANDARD_KEYS]
)
def test_every_key_of_a_standard_shape_is_a_named_one(
    name: str, body: Any, known: set[str]
) -> None:
    assert set(body) <= known, name


def test_a_misspelt_key_is_caught() -> None:
    body = {**(shapes_jobs.JOBS_GET.body or {}), "creater_user_name": "x"}
    assert lost(body, sdk.jobs.Job.from_dict(body).as_dict()) == ["/creater_user_name"]
