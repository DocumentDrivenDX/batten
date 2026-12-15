"""A job runs an application's own operation as its batch actor, over installed UMF tables
(SD-012 section 2.3), on a PostgreSQL 18 cluster that imitates Lakebase. Fabricated people,
principal and Jobs API; nothing here ran on a workspace."""

from __future__ import annotations

import json
from base64 import urlsafe_b64encode
from collections.abc import AsyncGenerator, Callable, Mapping
from pathlib import Path
from typing import Any

import psycopg
import pytest
from approval_desk.operations import DECLARED, ENTITLEMENTS
from batten.capabilities import Context, Proceed
from batten.contracts import (
    Actor,
    Operation,
    OperationCall,
    OperationOutcome,
    Resource,
)
from batten.hosting.databricks import _deployment, _job_command
from batten.hosting.databricks.__main__ import job_command
from batten.hosting.databricks._documents import digest
from batten.hosting.databricks.embedded import DatabricksBindings, job_main
from batten.jobs import JobsError, job
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.tables import TablePort
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.local.tables import grant_batch, install_tables
from hosted_fixtures import lakebase_fake
from job_release import SP, SP_ID, JobsApi, with_jobs
from lakebase_fake import APP, LakebaseFake
from pgsupport import q
from prepare_databricks_app import OWN_BUNDLE
from row_rule_model import CONFIGURATION, model
from table_deployment import ANA, BEN, CAM, RESOURCE, SUBJECTS
from test_own_operations import call
from test_served_tables import KEY, STORES, Place, running
from test_served_tables import install as install_desk

pytestmark = pytest.mark.integration

PEOPLE = {ANA: "library_ana", BEN: "library_ben", CAM: "library_cam"}
OPERATOR = Approver("ops", frozenset({"operator"}))
OTHER = "ffffffff-1111-2222-3333-444455556666"
MATERIAL = b"m" * 64
BATCH = Actor(SP, session=SP_ID, kind="batch")
OPERATIONS = (
    Operation("admit", True),
    Operation("notify", True),
    Operation("close", True),
    Operation("readers", False),
)
MAY_CALL = {
    "admit": ["worker", "reviewer"],
    "notify": ["worker"],
    "close": ["member"],  # a job function, but not for the jobs' principal
    "readers": ["member"],
}
BATCH_TABLES = {"writes": ["grant_access"], "reads": ["list_all_access"]}
FUNCTIONS = ("admit", "notify", "close")


def access(person: str) -> dict[str, object]:
    return {"acc_document": {"string": "plan"}, "acc_role": {"string": PEOPLE[person]}}


class Desk:
    """The application's own code. It also tries to use the tables as it may not."""

    made: list[Desk] = []

    def __init__(self, tables: TablePort, subjects: Mapping[str, str]) -> None:
        self.tables, self.subjects = tables, subjects
        self.calls: list[OperationCall] = []
        self.answers: list[Mapping[str, object]] = []
        self.made.append(self)

    async def prepare(self) -> None:
        await self.tables.prepare()

    async def aclose(self) -> None:
        await self.tables.aclose()

    async def table(
        self, actor: Actor, command: str, inputs: Mapping[str, object], key: str | None
    ) -> Mapping[str, Any]:
        return await self.tables.execute(
            actor,
            command,
            inputs,
            key=key,
            phase="invoke",
            mutation=key is not None,
        )

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        # The caller, and a person whom the code names by itself.
        for actor in (call.actor, Actor(ANA, session=SUBJECTS[ANA])):
            self.answers += [
                await self.table(actor, "grant_access", access(CAM), "k-1"),
                await self.table(actor, "list_all_access", {}, None),
            ]
        if call.operation != "readers":
            return OperationOutcome("succeeded", str(call.key), {})
        found = await self.table(call.actor, "list_all_access", {}, None)
        readers = [self.subjects[row["acc_role"]] for row in found["table"]["rows"]]
        return OperationOutcome("succeeded", "", {"readers": readers})


def argv(
    place: Place, function: str, run_key: str = "run-1", **inputs: str
) -> list[str]:
    folder = place.path / "deployment"
    approval = digest((folder / "environment.umf.json").read_bytes())
    return [
        str(folder / OWN_BUNDLE),
        str(folder),
        f"--function={function}",
        f"--run-key={run_key}",
        f"--inputs={json.dumps(inputs)}",
        f"--setting=BATTEN_ENVIRONMENT_SHA256={approval}",
        f"--setting=BATTEN_POSTGRES_RESOURCE={RESOURCE}",
        f"--setting=BATTEN_AUDIT_DIRECTORY={place.path / 'audit'}",
    ]


def job_process(monkeypatch: pytest.MonkeyPatch, place: Place) -> None:
    """Let `job_main` run in this process, on the place's database."""
    monkeypatch.setattr(
        _job_command, "connection_for", lambda _data: place.connection()
    )
    monkeypatch.setattr(_job_command, "workspace_user", lambda: SP_ID)
    # `--setting` writes the process environment; give each test one of its own.
    monkeypatch.setattr("os.environ", dict[str, str]())


async def approve(place: Place) -> None:
    """The first start asks for the permissions; a person then approves them."""
    with pytest.raises(PermissionsError, match="permission_pending"):
        async with running(place.app()):
            pytest.fail("the host started")
    await decide(place)


async def decide(place: Place) -> None:
    """A person approves every permission asked for."""
    connection = place.connection()
    source = ConnectionSource(
        SourceSettings(connection.conninfo, "batten_store"),
        password=connection.async_password,
    )
    try:
        store: Any = PostgresEventStore(source, keys=LedgerKeys(KEY))
        ledger = Ledger(store, Policy())
        for item in await ledger.pending(OPERATOR):
            await ledger.decide(
                item.request.id,
                "approve",
                OPERATOR,
                decision_id=f"d-{item.request.id}",
                expected_version=item.version,
            )
    finally:
        await source.aclose()


@pytest.fixture
def sessions(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Whom each UMF session on the tables was opened as."""
    found: list[tuple[str, str]] = []
    connect = HostedTables._connect

    def spy(tables: HostedTables, identity: Any) -> Any:
        found.append((identity.kind, identity.subject))
        return connect(tables, identity)

    monkeypatch.setattr(HostedTables, "_connect", spy)
    return found


class Desks(Place):
    """The library's deployment, its App and its job process."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, fake: LakebaseFake, name: str, path: Path
    ) -> None:
        self.monkeypatch = monkeypatch
        self.source = json.dumps(model()).encode()
        jobs = with_jobs(*FUNCTIONS)
        self.jobs_api = JobsApi(jobs["jobs"]["jobs"])
        self.asked = 0
        self.held: list[int] = []
        self.refused: list[str] = []
        super().__init__(
            fake,
            name,
            path,
            "embedded",
            self.bound(),
            authorization=None,
            operations=OPERATIONS,
            may_call=MAY_CALL,
            job_operations=FUNCTIONS,
            source=self.source,
            stores={
                "stores": STORES,
                "messaging": [],
                "hooks": ["admit"],
                "batch_tables": BATCH_TABLES,
            },
            **jobs,
        )

    def bound(self) -> DatabricksBindings:
        async def admit(
            call: OperationCall, context: Context, proceed: Proceed
        ) -> OperationOutcome:
            batch = context.batch_tables()
            person = str(call.inputs["reader"])
            await batch.write("grant_access", access(person), key=str(call.key))
            self.held.append(len((await batch.read("list_all_access", {})).rows))
            if (then := call.inputs.get("then")) is not None:
                try:
                    run = job(context, str(then))
                    await run.start({"reader": person}, run_key=str(call.key))
                except JobsError as error:
                    self.refused.append(error.code)
                    raise
            return await proceed()

        return DatabricksBindings(
            execution=Desk,
            hooks={"admit": admit},
            jobs_api=self.jobs_api,
            jobs_task=lambda _name, _function: {},
        )

    def for_job(self) -> DatabricksBindings:
        """The secrets come from the application, since no task parameter may hold one."""
        self.asked += 1
        material = urlsafe_b64encode(MATERIAL).decode()
        self.monkeypatch.setenv("BATTEN_LEDGER_KEY", urlsafe_b64encode(KEY).decode())
        self.monkeypatch.setenv("BATTEN_HOST_MATERIAL", material)
        return self.bound()

    def install(self) -> None:
        source = self.path / "library.umf.json"
        source.write_bytes(self.source)
        with psycopg.connect(
            self.fake.provisioning_dsn(self.database), autocommit=True
        ) as db:
            install_tables(
                db, source, CONFIGURATION, PEOPLE, {"editors": [ANA, BEN]}, APP
            )

    def grant(self) -> None:
        with psycopg.connect(
            self.fake.provisioning_dsn(self.database), autocommit=True
        ) as db:
            assert grant_batch(db, APP) == "library_batch"

    def revoke(self, *roles: str) -> None:
        """Take roles from the runtime login, as if an operator had never granted them."""
        with psycopg.connect(
            self.fake.provisioning_dsn(self.database), autocommit=True
        ) as db:
            for role in roles:
                db.execute(q(f'REVOKE {role} FROM "{APP}"'))

    def granted(self) -> list[tuple[Any, ...]]:
        return self.sql("SELECT * FROM library_app.access ORDER BY 1, 2")

    def recorded(self) -> list[tuple[Any, ...]]:
        return self.sql(
            "SELECT operation, status FROM batten_store.audit_events ORDER BY seq"
        )


@pytest.fixture
async def place(
    lakebase_fake: LakebaseFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Desks, None]:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")
    monkeypatch.setattr(Desk, "made", [])
    with lakebase_fake.database() as database:
        found = Desks(monkeypatch, lakebase_fake, database, tmp_path)
        await found.provision()
        found.install()
        job_process(monkeypatch, found)
        yield found


Said = pytest.CaptureFixture[str]


def refusal(run: Callable[[], object], capsys: Said, code: int = 2) -> str:
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        run()
    assert stopped.value.code == code
    return capsys.readouterr().err


async def test_a_job_writes_as_the_batch_actor_and_people_read_the_change(
    place: Desks,
) -> None:
    place.grant()
    await approve(place)
    Desk.made.clear()
    job_main(place.for_job, argv(place, "admit", reader=ANA))
    assert place.granted() == [("plan", "library_ana")] and place.held == [1]
    (desk,) = Desk.made
    assert [(c.operation, c.actor) for c in desk.calls] == [("admit", BATCH)]
    # The same map as the App's, and no way to a table outside the hook, for anyone.
    assert desk.subjects == {role: person for person, role in PEOPLE.items()}
    assert desk.answers == [{"error": {"code": "DENIED"}}] * 4
    assert place.recorded() == [
        ("admit", "started"),
        ("tables:batch:grant_access", "started"),
        ("tables:batch:grant_access", "ok"),
        ("tables:batch:list_all_access", "started"),
        ("tables:batch:list_all_access", "ok"),
        ("admit", "succeeded"),
    ]
    # A retried run has the run's key, so its write is the one already made.
    job_main(place.for_job, argv(place, "admit", reader=ANA))
    job_main(place.for_job, argv(place, "admit", "run-2", reader=BEN))
    assert place.granted() == [("plan", "library_ana"), ("plan", "library_ben")]
    assert place.held == [1, 1, 2]

    Desk.made.clear()
    async with running(place.app()) as client:
        for person, readers in ((ANA, [ANA]), (BEN, [BEN]), (CAM, [])):
            status, found = await call(client, person, "readers")
            assert (status, found["result"]) == (200, {"readers": readers}), found
        status, found = await call(client, ANA, "admit", reader=CAM)
        assert (status, found["status"]) == (403, "denied")
        # The App binds `batch_tables` too, for the hook of a person who may call it.
        status, found = await call(client, BEN, "admit", reader=CAM)
        assert (status, found["status"]) == (200, "succeeded"), found
    # The listed write stays refused to every person.
    (desk,) = Desk.made
    assert desk.subjects == {role: person for person, role in PEOPLE.items()}
    assert [a for a in desk.answers[::2]] == [{"error": {"code": "DENIED"}}] * 8
    assert place.granted() == [("plan", PEOPLE[person]) for person in (ANA, BEN, CAM)]


async def test_a_job_opens_no_session_as_a_person(
    place: Desks, sessions: list[tuple[str, str]]
) -> None:
    """Nor does it need a person's role, so the login has none of them here."""
    place.grant()
    await approve(place)
    place.revoke(*PEOPLE.values())
    sessions.clear()
    job_main(place.for_job, argv(place, "admit", reader=ANA))
    assert place.granted() == [("plan", "library_ana")]
    assert sessions and set(sessions) == {("batch", "application")}


async def test_a_job_runs_on_a_release_with_entitlements(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sessions: list[tuple[str, str]],
    capsys: Said,
) -> None:
    """The function names a resource. No row lets anyone act on it, and a job needs none."""
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")
    monkeypatch.setattr(Desk, "made", [])
    given = with_jobs("remind")
    bound = DatabricksBindings(
        execution=Desk,
        jobs_api=JobsApi(given["jobs"]["jobs"]),
        jobs_task=lambda _name, _function: {},
    )
    remind = Operation("remind", True, resource=Resource("request", "id", "decide"))
    with lakebase_fake.database() as database:
        place = Place(
            lakebase_fake,
            database,
            tmp_path,
            "embedded",
            bound,
            authorization=None,
            operations=(*DECLARED, remind),
            may_call={"decide": ["reviewer"], "list": ["member"], "remind": ["worker"]},
            entitlements=ENTITLEMENTS,
            job_operations=["remind"],
            **given,
        )
        await place.provision()
        install_desk(lakebase_fake, database)
        with psycopg.connect(
            lakebase_fake.provisioning_dsn(database), autocommit=True
        ) as db:
            grant_batch(db, APP)
        job_process(monkeypatch, place)

        def bindings() -> DatabricksBindings:
            material = urlsafe_b64encode(MATERIAL).decode()
            monkeypatch.setenv("BATTEN_LEDGER_KEY", urlsafe_b64encode(KEY).decode())
            monkeypatch.setenv("BATTEN_HOST_MATERIAL", material)
            return bound

        # The first run asks for the permissions, as an App's first start does.
        assert "permission_pending" in refusal(
            lambda: job_main(bindings, argv(place, "remind", id="request-1")), capsys
        )
        await decide(place)
        Desk.made.clear()
        job_main(bindings, argv(place, "remind", id="request-1"))
        (desk,) = Desk.made
        assert [(c.operation, c.actor) for c in desk.calls] == [("remind", BATCH)]
        assert set(sessions) == {("batch", "application")}


async def test_a_job_function_starts_another(place: Desks, capsys: Said) -> None:
    place.grant()
    await approve(place)
    Desk.made.clear()
    job_main(place.for_job, argv(place, "admit", reader=ANA, then="run-notify"))
    ((number, sent),) = place.jobs_api.started
    assert number == place.jobs_api.ids["batten-example.job.run-notify"]
    assert (sent["function"], sent["started_by"]) == ("notify", SP)
    # Databricks gives these parameters to the second run.
    given = argv(place, sent["function"], sent["run_key"], **json.loads(sent["inputs"]))
    job_main(place.for_job, given)
    last = Desk.made[-1].calls[0]
    assert (last.operation, last.actor, last.inputs) == (
        "notify",
        BATCH,
        {"reader": ANA},
    )
    refusal(
        lambda: job_main(
            place.for_job, argv(place, "admit", "run-3", reader=BEN, then="readers")
        ),
        capsys,
        code=1,
    )
    assert place.refused == ["unknown_job"] and len(place.jobs_api.started) == 1


async def test_only_the_bound_principal_runs_a_job(
    place: Desks, monkeypatch: pytest.MonkeyPatch, capsys: Said
) -> None:
    """A person's token and another service principal's, before anything is opened."""
    for signed_in in ("ana@example.org", OTHER):
        monkeypatch.setattr(_job_command, "workspace_user", lambda who=signed_in: who)
        said = refusal(lambda: job_main(place.for_job, argv(place, "admit")), capsys)
        assert "does not run as the bound service principal" in said
        assert (place.asked, Desk.made, place.recorded()) == (0, [], [])


async def test_what_a_job_lacks_is_named(place: Desks, capsys: Said) -> None:
    """Each is refused before the function: no declared job, none of its roles, no batch role for
    the login, no execution, and the stock command, which has no bindings."""
    said = refusal(lambda: job_main(place.for_job, argv(place, "readers")), capsys)
    assert "not declared as a job or schedule" in said
    place.grant()
    await approve(place)
    capsys.readouterr()
    with pytest.raises(SystemExit) as closed:  # `job: true`, but none of its roles
        job_main(place.for_job, argv(place, "close"))
    assert closed.value.code == 1
    assert json.loads(capsys.readouterr().out)["status"] == "denied"
    assert place.recorded() == [("close", "denied")]
    place.revoke("library_batch")
    said = refusal(lambda: job_main(place.for_job, argv(place, "admit")), capsys)
    assert "tables-migrate --grant-batch" in said

    def without() -> DatabricksBindings:
        place.for_job()
        return DatabricksBindings(jobs_api=object(), jobs_task=lambda *_: {})

    said = refusal(lambda: job_main(without, argv(place, "admit")), capsys)
    assert "must bind `execution`" in said
    assert job_command(argv(place, "admit")) == 2
    assert "operations of its own" in capsys.readouterr().err
    assert all(not desk.calls for desk in Desk.made) and place.granted() == []


__all__ = ["lakebase_fake"]  # the fixture, imported from hosted_fixtures
