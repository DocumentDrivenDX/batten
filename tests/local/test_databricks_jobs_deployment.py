from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment, _preparation
from batten.hosting.databricks.__main__ import definitions_command, job_command, main
from batten.hosting.databricks._deployment import Deployment, load, pin
from batten.hosting.databricks._job import (
    invocation_key,
    request_from,
    run_job,
    wheel_task,
)
from batten.hosting.databricks._preparation import prepare
from batten.hosting.databricks.identity import DatabricksIdentities, JobIdentity
from batten.umf_postgres.hosted import DatabaseUnreachable

POLICY = {"kind": "policy", "profile": "p", "resources": []}

SP = "service-principal:0a1b2c3d-1111-2222-3333-444455556666"
SP_ID = "0a1b2c3d-1111-2222-3333-444455556666"
USER = "user:person@example.org"
JOBS = {
    "jobs": [{"id": "import", "function": "submit", "timeout_ms": 5000}],
    "schedules": [
        {"id": "nightly", "function": "submit", "when": "0 2 * * *", "timezone": "UTC"}
    ],
    "prefix": "batten-example",
    "resource": "jobs:workspace/example",
}


def identities(
    service: bool = True, extra: tuple[str, ...] = ()
) -> dict[str, list[dict[str, object]]]:
    bindings: list[dict[str, object]] = [
        {"principal": USER, "subject": "123@456", "key": "business-key"}
    ]
    roles: list[dict[str, object]] = [{"role": "member", "principals": [USER]}]
    services = [SP, *extra] if service else []
    for principal in services:
        bindings.append({
            "principal": principal,
            "subject": principal.split(":")[1],
            "key": "k",
        })
    if services:
        roles.append({"role": "worker", "principals": services})
    return {"identityBindings": bindings, "roles": roles}


def published(names: list[str]) -> list[str]:
    return [f"{name}==0.1.0 --hash=sha256:{'0' * 64}" for name in sorted(names)]


def release_archive(
    tmp_path: Path,
    actions: tuple[dict[str, object], ...] = (
        {"id": "submit", "authorization": POLICY},
    ),
) -> Path:
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [{"extensions": {"umf.actions": {"actions": list(actions)}}}],
        "extensions": {"umf.app": {"roles": [{"id": "member"}, {"id": "worker"}]}},
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": pin("example.app", source)["sha256"],
        "operations": [action["id"] for action in actions],
    }).encode()
    worker = b"original worker"
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {**pin("example.app", source), "path": "application.umf.json"},
        "prepared": {
            "prepared.json": pin("p", prepared)["sha256"],
            "worker.mjs": pin("w", worker)["sha256"],
        },
    })
    archive = tmp_path / "app.bab"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
        bundle.writestr("prepared.json", prepared)
        bundle.writestr("worker.mjs", worker)
    for name in ("worker.mjs", "app.js", "app.css"):
        (tmp_path / name).write_bytes(f"hosted {name}".encode())
    return archive


def build(
    tmp_path: Path,
    jobs: object,
    people: object,
    capabilities: object | None = None,
    actions: tuple[dict[str, object], ...] = (
        {"id": "submit", "authorization": POLICY},
    ),
    mode: str = "standalone",
) -> tuple[Path, Path, str]:
    archive = release_archive(tmp_path, actions)
    people_file = tmp_path / "identities.json"
    people_file.write_text(json.dumps(people))
    jobs_file = None
    if jobs is not None:
        jobs_file = tmp_path / "jobs.json"
        jobs_file.write_text(json.dumps(jobs))
    capabilities_file = None
    if capabilities is not None:
        capabilities_file = tmp_path / "capabilities.json"
        capabilities_file.write_text(json.dumps(capabilities))
    with (
        patch.object(
            _preparation,
            "compile_install_statements",
            return_value=["SELECT 1"],
        ),
        patch.object(_preparation, "published_wheels", published),
    ):
        approval = prepare(
            archive,
            tmp_path,
            people_file,
            "postgres:example/app",
            jobs_file,
            capabilities_file,
            mode=mode,
            source=tmp_path,
        )
    return archive, tmp_path, approval


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


@pytest.fixture
def admitted(tmp_path: Path) -> tuple[Deployment, Path, Path, str]:
    archive, directory, approval = build(tmp_path, JOBS, identities())
    return load(directory, archive, approval), archive, directory, approval


def test_admits_jobs_with_one_service_principal_outside_access(
    admitted: tuple[Deployment, Path, Path, str],
) -> None:
    deployment = admitted[0]
    plan = deployment.jobs
    assert plan is not None
    assert (plan.prefix, plan.run_as, plan.functions) == (
        "batten-example",
        SP,
        frozenset({"submit"}),
    )
    assert deployment.identities[SP]["roles"] == ["worker"]
    assert deployment.identities[SP]["email"] == ""
    environment = json.loads((admitted[2] / "environment.umf.json").read_text())
    assert environment["extensions"]["batten.environment"]["access"]["use"] == [USER]


@pytest.mark.parametrize(
    "jobs,people,message",
    [
        (None, identities(), "service principal without a jobs requirement"),
        (JOBS, identities(service=False), "exactly one service principal"),
        (
            {
                **JOBS,
                "schedules": [
                    {
                        "id": "x",
                        "function": "missing",
                        "when": "* * * * *",
                        "timezone": "UTC",
                    }
                ],
            },
            identities(),
            "job function is not an application operation",
        ),
        (
            {**JOBS, "jobs": [{"id": "BAD", "function": "submit"}]},
            identities(),
            "invalid jobs declaration",
        ),
    ],
)
def test_refuses_unsound_jobs_composition(
    tmp_path: Path, jobs: object, people: object, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        build(tmp_path, jobs, people)


def test_a_function_named_with_an_underscore_is_admitted(tmp_path: Path) -> None:
    jobs = {
        **JOBS,
        "jobs": [{"id": "refresh", "function": "views_refresh"}],
        "schedules": [
            {
                "id": "nightly",
                "function": "views_refresh",
                "when": "0 2 * * *",
                "timezone": "UTC",
            }
        ],
    }
    actions: tuple[dict[str, object], ...] = (
        {"id": "views_refresh", "authorization": POLICY},
    )
    archive, directory, approval = build(tmp_path, jobs, identities(), actions=actions)
    plan = load(directory, archive, approval).jobs
    assert plan is not None and plan.functions == frozenset({"views_refresh"})


def test_two_service_principals_are_refused(tmp_path: Path) -> None:
    other = "service-principal:ffffffff-1111-2222-3333-444455556666"
    with pytest.raises(ValueError, match="exactly one service principal.*found 2"):
        build(tmp_path, JOBS, identities(extra=(other,)))


async def test_the_service_principal_cannot_sign_in_over_http(
    admitted: tuple[Deployment, Path, Path, str],
) -> None:
    from starlette.requests import Request

    deployment = admitted[0]
    http = DatabricksIdentities(deployment)
    headers = [
        (b"x-forwarded-email", b"worker@example.org"),
        (b"x-forwarded-user", SP_ID.encode()),
    ]
    assert http.resolve(Request({"type": "http", "headers": headers})) is None
    assert deployment.jobs is not None
    service = JobIdentity(deployment, deployment.jobs).actor()
    assert service.kind == "batch"
    assert await http.check(service, "submit")
    assert not await http.check(service, "snapshot")
    assert not await http.check(Actor(SP, session=SP_ID), "submit")


async def test_job_identity_admits_only_the_batch_principal_for_declared_functions(
    admitted: tuple[Deployment, Path, Path, str],
) -> None:
    deployment = admitted[0]
    assert deployment.jobs is not None
    identity = JobIdentity(deployment, deployment.jobs)
    actor = identity.actor()
    assert await identity.check(actor, "submit")
    assert not await identity.check(actor, "snapshot")
    person = Actor(USER, session="123@456")
    assert not await identity.check(person, "submit")
    assert not await identity.check(Actor(SP, session=SP_ID), "submit")


class Provider:
    def __init__(self, status: str = "succeeded") -> None:
        self.calls: list[OperationCall] = []
        self.status = status

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        return OperationOutcome(self.status, call.key or "", {"secret": "x"}, "nope")

    async def aclose(self) -> None:
        return None


class Log:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str]] = []

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.frames.append((actor.subject, operation, status))


async def test_run_job_invokes_the_function_as_the_service_principal(
    admitted: tuple[Deployment, Path, Path, str],
) -> None:
    deployment = admitted[0]
    provider, log = Provider(), Log()
    request = request_from("submit", '{"n": 1}', "", "98765", "ada")
    outcome = await run_job(deployment, provider, log, request)
    assert outcome.status == "succeeded"
    (call,) = provider.calls
    assert (call.operation, dict(call.inputs)) == ("submit", {"n": 1})
    assert call.actor == Actor(SP, session=SP_ID, kind="batch")
    assert call.key == invocation_key(request) and len(call.key) == 32
    assert ("submit", "succeeded") in [(f[1], f[2]) for f in log.frames]


async def test_run_job_refuses_undeclared_functions_and_unadmitted_inputs(
    admitted: tuple[Deployment, Path, Path, str],
) -> None:
    deployment = admitted[0]
    provider = Provider()
    with pytest.raises(ValueError, match="not declared"):
        await run_job(
            deployment, provider, Log(), request_from("snapshot", "{}", "k", "", "")
        )
    assert provider.calls == []
    with pytest.raises(ValueError, match="object"):
        request_from("submit", "[1]", "k", "", "")
    with pytest.raises(ValueError, match="exceed"):
        request_from("submit", json.dumps({"x": "y" * 9000}), "k", "", "")
    with pytest.raises(ValueError, match="run key or run id"):
        request_from("submit", "{}", "", "", "")


def test_run_key_falls_back_to_the_databricks_run_id_and_keys_are_stable() -> None:
    first = request_from("submit", "{}", "", "7", "")
    assert first.run_key == "run-7"
    assert invocation_key(first) == invocation_key(
        request_from("submit", "{}", "", "7", "")
    )
    assert invocation_key(first) != invocation_key(
        request_from("submit", "{}", "", "8", "")
    )


def test_wheel_task_keeps_operator_compute_and_rejects_overrides() -> None:
    build_task = wheel_task({"environment_key": "default"}, "/v/app.bab", "/v/deploy")
    task = build_task("n", "submit")
    assert task["environment_key"] == "default" and task["task_key"] == "run"
    wheel = task["python_wheel_task"]
    assert isinstance(wheel, dict) and wheel["entry_point"] == "batten-databricks"
    parameters = wheel["parameters"]
    assert isinstance(parameters, list)
    assert parameters[:3] == ["job", "/v/app.bab", "/v/deploy"]
    assert "{{job.parameters.function}}" in parameters
    with pytest.raises(ValueError, match="must not set"):
        wheel_task({"python_wheel_task": {}}, "a", "b")


def test_definitions_command_prints_one_job_per_declaration(
    admitted: tuple[Deployment, Path, Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, archive, directory, approval = admitted
    template = tmp_path / "task.json"
    template.write_text('{"environment_key": "default"}')
    monkeypatch.setenv("BATTEN_ENVIRONMENT_SHA256", approval)
    monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", "postgres:example/app")
    monkeypatch.setattr(
        _deployment, "installed", lambda: _deployment.locked(_deployment.OPERATOR)
    )
    code = definitions_command([
        str(archive),
        str(directory),
        "--task-template",
        str(template),
        "--bundle-path",
        "/v/app.bab",
        "--deployment-path",
        "/v/deploy",
    ])
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert set(printed) == {
        "batten-example.job.import",
        "batten-example.schedule.nightly",
    }
    for definition in printed.values():
        assert definition["run_as"] == {"service_principal_name": SP_ID}
    nightly = printed["batten-example.schedule.nightly"]
    assert nightly["schedule"] == {
        "quartz_cron_expression": "0 0 2 * * ?",
        "timezone_id": "UTC",
        "pause_status": "UNPAUSED",
    }
    assert {p["name"]: p["default"] for p in nightly["parameters"]}[
        "started_by"
    ] == "schedule"
    assert printed["batten-example.job.import"]["timeout_seconds"] == 605


def test_job_command_refuses_without_the_approved_environment(
    admitted: tuple[Deployment, Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, archive, directory, _ = admitted
    monkeypatch.setenv("BATTEN_ENVIRONMENT_SHA256", "wrong")
    monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", "postgres:example/app")
    code = job_command([
        str(archive),
        str(directory),
        "--function",
        "submit",
        "--run-id",
        "1",
    ])
    assert code == 2
    assert "environment approval digest differs" in capsys.readouterr().err


def test_job_command_runs_the_function_as_the_batch_identity_with_a_stable_key(
    admitted: tuple[Deployment, Path, Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, archive, directory, approval = admitted
    provider = Provider()

    class FabricatedConnection:
        conninfo = ""
        async_password = None

    @contextmanager
    def fabricated_stage(
        _deployment: Deployment, _database: object
    ) -> Generator[tuple[Provider, Path], None, None]:
        yield provider, tmp_path

    monkeypatch.setattr(
        "batten.hosting.databricks._job_command.stage", fabricated_stage
    )
    monkeypatch.setattr(
        "batten.hosting.databricks._job_command.connection_for",
        lambda _binding: FabricatedConnection(),
    )
    monkeypatch.setenv("BATTEN_ENVIRONMENT_SHA256", approval)
    monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", "postgres:example/app")
    monkeypatch.setenv("BATTEN_AUDIT_DIRECTORY", str(tmp_path / "audit"))
    monkeypatch.setattr(
        "batten.hosting.databricks._job_command.workspace_user", lambda: SP_ID
    )
    argv = [
        str(archive),
        str(directory),
        "--function",
        "submit",
        "--inputs",
        '{"n": 1}',
        "--run-key",
        "run-42",
    ]
    assert job_command(argv) == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "succeeded",
        "code": "nope",
    }
    assert job_command(argv) == 0
    capsys.readouterr()
    (first, second) = provider.calls
    assert first.actor == Actor(SP, session=SP_ID, kind="batch")
    assert second.actor == first.actor
    assert first.key == second.key
    assert first.key == invocation_key(
        request_from("submit", '{"n": 1}', "run-42", "", "")
    )
    assert len(first.key or "") == 32
    provider.status = "failed"
    assert job_command(argv) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"

    async def rejected() -> None:
        raise DatabaseUnreachable("database_login_rejected")

    ran = len(provider.calls)
    monkeypatch.setattr(provider, "prepare", rejected)
    monkeypatch.setattr("sys.argv", ["batten-databricks", "job", *argv])
    with pytest.raises(SystemExit) as left:
        main()
    assert left.value.code == 2 and len(provider.calls) == ran
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.endswith("job refused: database_login_rejected\n")
