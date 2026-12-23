"""An embedding application starts a job with its own bindings, on local PostgreSQL 18: a
fabricated principal and a fabricated hook that calls a declared connection. The UMF worker is
replaced by a fake; nothing here ran on a workspace."""

from __future__ import annotations

import asyncio
import json
import time
from base64 import b64encode
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from batten.capabilities import Context, Person, Proceed, StorageBindingConfig
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.hosting.databricks import _job_command
from batten.hosting.databricks.__main__ import definitions_command, job_command
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._egress import egress_binding
from batten.hosting.databricks.embedded import DatabricksBindings, job_main
from batten.jobs import JobsError, job
from batten.network.egress import RawResponse
from batten.network.egress.address import PUBLIC_ONLY
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from job_release import JobsApi
from pgsupport import LOGIN, PgServer
from test_databricks_capabilities import approve
from test_databricks_embedded import AUDIT, KEY, SUBMIT, Place, cohort
from test_databricks_jobs_deployment import JOBS, SP, SP_ID, USER, build, identities

__all__ = ["cohort"]  # the fixture pins the installed versions here too

pytestmark = pytest.mark.integration
OTHER = "ffffffff-1111-2222-3333-444455556666"
BARE: dict[str, object] = {"id": "bare"}  # declares no authorization
ACTIONS = (SUBMIT, BARE, *({**SUBMIT, "id": i} for i in ("other", "parent", "follow")))
CAPABILITIES = {
    "hooks": ["submit", "bare", "parent"],
    "connections": [
        {
            "id": "feed",
            "host": "feed.example.org",
            "methods": ["GET"],
            "limits": {"timeout_ms": 1000, "response_bytes": 1000},
        }
    ],
    "stores": {**AUDIT, "components": ["audit", "permissions"]},
}
DECLARED: dict[str, Any] = {
    **JOBS,
    "jobs": [
        {"id": "import", "function": "submit", "timeout_ms": 120_000},
        {"id": "bare", "function": "bare"},
        {"id": "parent", "function": "parent"},
        {"id": "follow-up", "function": "follow"},
    ],
    "max_seconds": 600,
}


class JobPlace(Place):
    """An embedded deployment whose hook does the work, and the application's bindings."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *given: Any) -> None:
        super().__init__(*given)
        self.monkeypatch = monkeypatch
        self.files: list[str] = []
        self.actors: list[Actor] = []
        self.seconds: list[float] = []
        self.recorded: list[list[tuple[Any, ...]]] = []  # when each request left
        self.asked = 0
        self.jobs_api: JobsApi | None = JobsApi(DECLARED["jobs"])
        self.refused: list[str] = []
        self.archive, self.directory, self.approval = build(
            self.path,
            DECLARED,
            identities(),
            CAPABILITIES,
            ACTIONS,
            "embedded",
        )

    def bindings(self) -> DatabricksBindings:
        self.asked += 1
        # A secret is no task parameter, so the application brings it (from a secret scope).
        self.monkeypatch.setenv("BATTEN_LEDGER_KEY", b64encode(KEY).decode())
        place = self

        class Transport:
            address_policy = PUBLIC_ONLY

            async def send(self, **_: Any) -> RawResponse:
                place.recorded.append(place.rows())
                return RawResponse(200, {}, b"fabricated")

        class Files:
            async def prepare(self) -> None:
                place.files.append("prepared")

            async def aclose(self) -> None:
                place.files.append(f"closed after {len(place.actors)}")

        async def hook(
            call: OperationCall, context: Context, proceed: Proceed
        ) -> OperationOutcome:
            assert call.scope is not None
            place.actors.append(call.actor)
            place.seconds.append(call.scope.deadline_monotonic - time.monotonic())
            await context.egress().connection("feed").request("GET", "/items")
            return await proceed()

        async def parent(
            call: OperationCall, context: Context, proceed: Proceed
        ) -> OperationOutcome:
            place.actors.append(call.actor)
            try:
                wanted = job(context, str(call.inputs["job"]))
                await wanted.start({"item": "one"}, run_key="parent-1")
            except JobsError as error:
                place.refused.append(error.code)
                raise
            return await proceed()

        return DatabricksBindings(
            hooks={"submit": hook, "bare": hook, "parent": parent},
            egress=replace(egress_binding(), transport=Transport()),
            storage=StorageBindingConfig({"files": cast(Any, Files())}),
            jobs_api=self.jobs_api,
            jobs_task=lambda _name, _function: {},
        )

    def argv(self, function: str = "submit") -> list[str]:
        """What a run gets as its task parameters, with nothing set on the compute."""
        return [
            str(self.archive),
            str(self.directory),
            f"--function={function}",
            "--run-key=run-1",
            f"--setting=BATTEN_ENVIRONMENT_SHA256={self.approval}",
            "--setting=BATTEN_POSTGRES_RESOURCE=postgres:example/app",
            f"--setting=BATTEN_AUDIT_DIRECTORY={self.path / 'audit'}",
        ]

    def approve(self) -> None:
        """The first start submits the release's requests; a person then approves them."""
        with pytest.raises(SystemExit) as pending:
            job_main(self.bindings, self.argv())
        assert pending.value.code == 2 and self.actors == []

        async def decide() -> None:
            source = ConnectionSource(
                SourceSettings(
                    self.server.conninfo(LOGIN, self.database), "batten_store"
                )
            )
            try:
                store: Any = PostgresEventStore(source, keys=LedgerKeys(KEY))
                await approve(store, load(self.directory, self.archive, self.approval))
            finally:
                await source.aclose()

        asyncio.run(decide())
        self.asked = 0


@pytest.fixture
def place(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> JobPlace:
    found = JobPlace(monkeypatch, tmp_path, pg_server, new_database(True))

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Any, Path]]:
        yield found.worker, tmp_path

    monkeypatch.setattr(_job_command, "stage", stage)
    monkeypatch.setattr(
        _job_command,
        "connection_for",
        lambda _data: pg_server.conninfo(LOGIN, found.database),
    )
    monkeypatch.setattr(_job_command, "workspace_user", lambda: SP_ID)
    # `--setting` writes the process environment; give each test one of its own.
    monkeypatch.setattr("os.environ", dict[str, str]())
    return found


def test_a_hook_runs_as_the_application_with_the_applications_bindings(
    place: JobPlace, capsys: pytest.CaptureFixture[str]
) -> None:
    place.approve()
    capsys.readouterr()
    place.files.clear()
    job_main(place.bindings, place.argv())  # returns: an exit would be a failed run
    assert json.loads(capsys.readouterr().out)["status"] == "succeeded"
    assert place.actors == [Actor(SP, session=SP_ID, kind="batch")]
    assert [c.operation for c in place.worker.calls] == ["submit"]
    assert place.files == ["prepared", "closed after 1"]
    assert 100 < place.seconds[0] <= 120  # declared, under the operator's 600
    # The request was on the durable record before it left.
    assert place.recorded == [[("submit", "started"), ("egress:feed", "GET started")]]
    assert place.rows() == [
        ("submit", "started"),
        ("egress:feed", "GET started"),
        ("egress:feed", "GET 200"),
        ("submit", "succeeded"),
    ]


@pytest.mark.parametrize("signed_in", ["person@example.org", OTHER, ""])
def test_a_person_or_another_principal_is_refused_before_anything_opens(
    place: JobPlace,
    signed_in: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(_job_command, "workspace_user", lambda: signed_in)
    with pytest.raises(SystemExit) as refused:
        job_main(place.bindings, place.argv())
    said = capsys.readouterr().err
    assert refused.value.code == 2
    assert "does not run as the bound service principal" in said
    assert "person@example.org" not in said
    assert (place.asked, place.actors, place.rows()) == (0, [], [])


def test_only_a_declared_and_authorized_function_runs(
    place: JobPlace, capsys: pytest.CaptureFixture[str]
) -> None:
    place.approve()
    capsys.readouterr()
    with pytest.raises(SystemExit) as undeclared:
        job_main(place.bindings, place.argv("other"))
    assert undeclared.value.code == 2
    assert "not declared as a job or schedule" in capsys.readouterr().err
    with pytest.raises(SystemExit) as bare:
        job_main(place.bindings, place.argv("bare"))
    assert bare.value.code == 1
    assert json.loads(capsys.readouterr().out)["status"] == "denied"
    assert place.actors == [] and place.worker.calls == []
    assert place.rows() == [("bare", "denied")]


def test_a_job_function_starts_another_declared_job_function(
    place: JobPlace, capsys: pytest.CaptureFixture[str]
) -> None:
    place.approve()
    capsys.readouterr()
    job_main(place.bindings, [*place.argv("parent"), '--inputs={"job": "follow-up"}'])
    assert json.loads(capsys.readouterr().out)["status"] == "succeeded"
    assert place.actors == [Actor(SP, session=SP_ID, kind="batch")]
    assert place.jobs_api is not None
    [(number, sent)] = place.jobs_api.started
    assert number == place.jobs_api.ids["batten-example.job.follow-up"]
    assert (sent["function"], sent["started_by"]) == ("follow", SP)
    assert place.rows() == [
        ("parent", "started"),
        ("jobs:start:follow-up", "started"),
        ("jobs:start:follow-up", "ok"),
        ("parent", "succeeded"),
    ]
    # What Databricks then passes to the second run is a run this process admits.
    argv = [a for a in place.argv("follow") if not a.startswith("--run-key")]
    argv += [f"--{n.replace('_', '-')}={sent[n]}" for n in ("inputs", "run_key")]
    job_main(place.bindings, [*argv, f"--started-by={sent['started_by']}"])
    assert [c.operation for c in place.worker.calls] == ["parent", "follow"]
    assert place.worker.calls[1].inputs == {"item": "one"}
    assert place.worker.calls[1].actor == Actor(SP, session=SP_ID, kind="batch")


@pytest.mark.parametrize("wanted", ["other", "follow", "nightly"])
def test_a_job_function_cannot_start_what_is_not_a_declared_job(
    place: JobPlace, wanted: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """An operation that is no job, a job's function in place of its id, and a schedule."""
    place.approve()
    capsys.readouterr()
    with pytest.raises(SystemExit) as failed:
        job_main(
            place.bindings, [*place.argv("parent"), f'--inputs={{"job": "{wanted}"}}']
        )
    assert failed.value.code == 1
    assert json.loads(capsys.readouterr().out)["status"] != "succeeded"
    assert place.refused == ["unknown_job"]
    assert place.jobs_api is not None and place.jobs_api.started == []
    assert place.worker.calls == []


def test_a_release_that_declares_jobs_needs_the_jobs_api(
    place: JobPlace, capsys: pytest.CaptureFixture[str]
) -> None:
    place.approve()
    capsys.readouterr()
    place.jobs_api = None
    with pytest.raises(SystemExit) as refused:
        job_main(place.bindings, place.argv("parent"))
    assert refused.value.code == 2
    assert "need jobs_api and jobs_task" in capsys.readouterr().err
    assert place.actors == [] and place.worker.calls == []


def test_a_secret_is_not_taken_as_a_setting(
    place: JobPlace, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        job_main(
            place.bindings, [*place.argv(), "--setting=BATTEN_LEDGER_KEY=fabricated"]
        )
    said = capsys.readouterr().err
    assert refused.value.code == 2 and place.asked == 0
    assert "unsupported --setting name" in said and "fabricated" not in said


def test_the_stock_command_names_the_applications_own_way(
    place: JobPlace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert job_command(place.argv()) == 2
    said = capsys.readouterr().err
    assert "embedded.job_main" in said and "--entry-point PACKAGE:NAME" in said
    assert place.rows() == []


def test_the_definitions_call_the_applications_entry_point(
    place: JobPlace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("BATTEN_ENVIRONMENT_SHA256", place.approval)
    monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", "postgres:example/app")
    template = place.path / "task.json"
    template.write_text('{"environment_key": "default"}')
    argv = [str(place.archive), str(place.directory), f"--task-template={template}"]
    argv += ["--bundle-path=/v/app.bab", "--deployment-path=/v/deploy"]
    assert definitions_command(argv) == 2
    assert "embedded.job_main" in capsys.readouterr().err
    assert definitions_command([*argv, "--entry-point=desk"]) == 2
    assert "needs PACKAGE:NAME" in capsys.readouterr().err
    assert definitions_command([*argv, "--entry-point=desk-app:desk-job"]) == 0
    printed: Mapping[str, Any] = json.loads(capsys.readouterr().out)
    for definition in printed.values():
        assert definition["run_as"] == {"service_principal_name": SP_ID}
        wheel = definition["tasks"][0]["python_wheel_task"]
        assert (wheel["package_name"], wheel["entry_point"]) == ("desk-app", "desk-job")
        assert wheel["parameters"][:3] == ["/v/app.bab", "/v/deploy", "--function"]
        assert (
            f"--setting=BATTEN_ENVIRONMENT_SHA256={place.approval}"
            in (wheel["parameters"])
        )


def test_a_release_prepared_for_the_standalone_host_is_refused(
    place: JobPlace, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only an embedded deployment always has the durable audit record."""
    place.archive, place.directory, place.approval = build(
        place.path, DECLARED, identities(), CAPABILITIES, ACTIONS
    )
    with pytest.raises(SystemExit) as refused:
        job_main(place.bindings, place.argv())
    assert refused.value.code == 2 and place.asked == 0
    assert "not prepared for an embedded host" in capsys.readouterr().err


@pytest.mark.parametrize("grouped", [False, True])
def test_a_hook_asks_whether_a_person_is_still_admitted(
    place: JobPlace, grouped: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    people: dict[str, Any] = dict(identities())
    if grouped:
        people["groupRoles"] = [{"group": "123456", "roles": ["worker"]}]
    place.archive, place.directory, place.approval = build(
        place.path,
        DECLARED,
        people,
        {**CAPABILITIES, "people": {"operations": ["read"]}},
        ACTIONS,
        "embedded",
    )
    told: list[Person | None] = []

    async def hook(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        told.append(await context.person(USER))
        told.append(await context.person("user:other@example.org"))
        return await proceed()

    def bindings() -> DatabricksBindings:
        given = place.bindings()
        return replace(given, hooks={**given.hooks, "submit": hook})

    place.approve()
    capsys.readouterr()
    job_main(bindings, place.argv())
    assert json.loads(capsys.readouterr().out)["status"] == "succeeded"
    assert told == [Person(USER, frozenset({"member"}), not grouped), None]
    asked = [("people:read:roster", "started"), ("people:read:roster", "ok")]
    assert place.rows() == [("submit", "started"), *asked * 2, ("submit", "succeeded")]
