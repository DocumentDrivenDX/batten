from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid5

import psycopg
import pytest
from batten.capabilities import Context, Proceed
from batten.contracts import Actor, Operation, OperationCall, OperationOutcome
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._job import request_from
from batten.hosting.databricks._job_command import _staged, execute_job
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.databricks._stores import provision_stores
from batten.hosting.databricks.embedded import DatabricksBindings, EmbeddedHost
from batten.hosting.databricks.identity import TokenVerifier, Verified
from batten.lakebase import LakebasePin
from batten.permissions import PermissionsError
from batten.tables.execution import TableExecution
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.signing import encode
from hosted_fixtures import lakebase_fake
from job_process import decide
from job_release import JobsApi, with_jobs
from lakebase_fake import APP, ENDPOINT, LakebaseFake
from pgsupport import q
from psycopg import sql
from shared_person_model import SCHEMA, model
from table_deployment import (
    ANA,
    BEN,
    ORIGIN,
    SUBJECTS,
    headers,
    roster,
    table_deployment,
)
from test_served_tables import KEY, STORES, cohort, embedding, post, running
from test_shared_install import AUTHORIZATION, SharedOperator, operator_database

pytestmark = pytest.mark.integration
ADMISSION = {
    "schema": "batten_store",
    "components": ["audit", "identity"],
    "sharesApplicationData": True,
}


def members() -> dict[str, object]:
    return {**roster(), "roles": [{"role": "member", "principals": list(SUBJECTS)}]}


def permanent(person: str) -> str:
    return "workspace-user:" + SUBJECTS[person].split("@")[0]


async def started(
    fake: LakebaseFake,
    database: str,
    path: Path,
    key: str | None,
    shared: bool,
    *,
    people: dict[str, object] | None = None,
    verifier: TokenVerifier | None = None,
    mode: str = "standalone",
    stores: dict[str, object] | None = None,
) -> Any:
    deployment = table_deployment(
        path,
        DataBinding(HOSTED, LakebasePin(fake.host, database, ENDPOINT), shared=shared),
        mode=mode,
        authorization=AUTHORIZATION,
        people=people or members(),
        source=json.dumps(model()).encode(),
        stores=stores or {"stores": STORES, "messaging": []},
    )[0]
    credentials = fake.credentials()
    connection = HostedConnection(
        fake.conninfo(database, APP), credentials.password_sync, credentials.invalidate
    )
    settings: dict[str, Any] = {
        "origin": ORIGIN,
        "audit": path / "audit",
        "verifier": verifier,
        "ledger_key": KEY,
        "host_material": os.urandom(64),
        "identity_key": key,
    }
    if mode == "embedded":
        return deployment, lambda: embedding(
            EmbeddedHost(deployment, connection, platform=APPS_PLATFORM, **settings)
        )
    return deployment, lambda: create_app(deployment, connection, **settings)


def rows_of(answer: Any) -> list[str]:
    return [row["note_id"] for row in answer["table"]["rows"]]


def rows(answer: Any) -> list[str]:
    assert answer.status_code == 200, answer.text
    return [row["note_id"] for row in answer.json()["result"]["rows"]]


@pytest.mark.parametrize(
    ("mode", "stores"),
    [("standalone", None), ("embedded", None), ("standalone", {"stores": ADMISSION})],
)
async def test_the_host_signs_each_person_and_records_their_first_admission(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    stores: dict[str, object] | None,
) -> None:
    operator = SharedOperator(tmp_path / "operator", monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        key = key_file.read_text()
        deployment, app = await started(
            lakebase_fake, name, tmp_path / "d", key, True, mode=mode, stores=stores
        )
        await provision_stores(
            deployment, HostedConnection(lakebase_fake.provisioning_dsn(name)), [APP]
        )
        async with running(app()) as client:
            for person, note in ((ANA, "n1"), (BEN, "n2")):
                done = await post(
                    client,
                    person,
                    "add_note",
                    f"k-{note}",
                    note_id=note,
                    note_owner=permanent(person),
                    note_body="fabricated",
                )
                assert done.status_code == 200, done.text
            posed = await post(
                client,
                ANA,
                "add_note",
                "k-n3",
                note_id="n3",
                note_owner=permanent(BEN),
                note_body="fabricated",
            )
            assert posed.status_code != 200
            assert rows(await post(client, ANA, "list_notes")) == ["n1"]
            assert rows(await post(client, BEN, "list_notes")) == ["n2"]
        platform = psycopg.connect(lakebase_fake.admin + f" dbname={name}")
        with platform:
            seen, firsts = facts(platform)
        assert seen == [(permanent(ANA), "roster"), (permanent(BEN), "roster")]
        assert firsts == [(permanent(ANA),), (permanent(BEN),)]
        record = (tmp_path / "d" / "audit" / "audit.jsonl").read_text()
        assert key.strip().split(".")[1] not in record


OWN = (
    Operation("add_note", True),
    Operation("list_notes", False),
    Operation("sweep", True),
)


def job_deployment(fake: LakebaseFake, name: str, path: Path) -> Any:
    jobs = with_jobs("sweep")
    return table_deployment(
        path,
        DataBinding(HOSTED, LakebasePin(fake.host, name, ENDPOINT), shared=True),
        authorization=None,
        operations=OWN,
        may_call={
            "add_note": ["member"],
            "list_notes": ["reviewer"],
            "sweep": ["worker"],
        },
        job_operations=["sweep"],
        source=json.dumps(model()).encode(),
        stores={
            "stores": STORES,
            "messaging": [],
            "batch_tables": {"reads": ["list_notes"], "writes": ["add_note"]},
            "hooks": ["sweep"],
        },
        **jobs,
    )[0]


async def test_a_job_signs_batch_work_and_nobody_else(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path / "operator", monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        deployment = job_deployment(lakebase_fake, name, tmp_path / "d")
        credentials = lakebase_fake.credentials()
        connection = HostedConnection(
            lakebase_fake.conninfo(name, APP),
            credentials.password_sync,
            credentials.invalidate,
        )
        ports: list[Any] = []

        def build(tables: Any, subjects: Any) -> TableExecution:
            ports.append(tables)
            return TableExecution(tables, OWN)

        bindings = DatabricksBindings(execution=build)
        staged = _staged(
            deployment, connection, bindings, os.urandom(64), key_file.read_text()
        )
        with staged as (execution, _):
            served = cast(Any, execution)
            await served.prepare()
            try:
                added = await served.batch.execute(
                    "add_note",
                    {
                        "note_id": {"string": "j1"},
                        "note_owner": {"string": permanent(ANA)},
                        "note_body": {"string": "fabricated"},
                    },
                    key="job-1",
                    mutation=True,
                )
                assert "error" not in added, added
                every = await served.batch.execute(
                    "list_notes", {}, key=None, mutation=False
                )
                assert rows_of(every) == ["j1"]
                (port,) = ports
                person = await port.execute(
                    Actor(ANA, session=SUBJECTS[ANA]),
                    "list_notes",
                    {},
                    key=None,
                    phase="invoke",
                    mutation=False,
                )
                assert person == {"error": {"code": "DENIED"}}
            finally:
                await served.aclose()


async def test_the_job_command_runs_on_the_shared_installation_with_its_key(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path / "operator", monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        deployment = job_deployment(lakebase_fake, name, tmp_path / "d")
        await provision_stores(
            deployment, HostedConnection(lakebase_fake.provisioning_dsn(name)), [APP]
        )
        written: list[int] = []

        async def sweep(
            call: OperationCall, context: Context, proceed: Proceed
        ) -> OperationOutcome:
            batch = context.batch_tables()
            values = {
                "note_id": {"string": "j1"},
                "note_owner": {"string": permanent(ANA)},
                "note_body": {"string": "fabricated"},
            }
            await batch.write("add_note", values, key=str(call.key))
            written.append(len((await batch.read("list_notes", {})).rows))
            return OperationOutcome("succeeded", str(call.key), {})

        bindings = DatabricksBindings(
            execution=lambda tables, _subjects: TableExecution(tables, OWN),
            hooks={"sweep": sweep},
            jobs_api=JobsApi(with_jobs("sweep")["jobs"]["jobs"]),
            jobs_task=lambda _name, _function: {},
        )
        credentials = lakebase_fake.credentials()
        connection = HostedConnection(
            lakebase_fake.conninfo(name, APP),
            credentials.password_sync,
            credentials.invalidate,
        )
        request = request_from("sweep", "{}", "run-1", "1", "", "")
        material = os.urandom(64)

        async def run(key: str | None) -> int:
            return await execute_job(
                deployment,
                connection,
                tmp_path / "audit",
                request,
                bindings,
                ledger_key=KEY,
                host_material=material,
                identity_key=key,
            )

        with pytest.raises(PermissionsError, match="permission_pending"):
            await run(key_file.read_text())
        await decide(cast(Any, SimpleNamespace(connection=lambda: connection)))
        assert (await run(key_file.read_text()), written) == (0, [1])
        with pytest.raises(ValueError, match="identity key"):
            await run(None)


GROUP = "777"
CAM = "user:cam@example.org"


class Workspace:
    def __init__(self) -> None:
        self.people = {ANA: ("1", frozenset[str]()), CAM: ("3", frozenset({GROUP}))}

    async def verify(self, token: str) -> Verified | None:
        for person, (user, groups) in self.people.items():
            if token == "token-" + person:
                return (user, person.removeprefix("user:"), groups)
        return None


def by_group() -> dict[str, object]:
    return {
        "identityBindings": [
            {"principal": ANA, "subject": SUBJECTS[ANA], "key": "key-ana"}
        ],
        "roles": [{"role": "member", "principals": [ANA]}],
        "groupRoles": [{"group": GROUP, "roles": ["member"], "admit": True}],
    }


async def ask(client: Any, person: str, operation: str, **inputs: str) -> Any:
    user = "1" if person == ANA else "3"
    return await client.post(
        f"/api/operations/{operation}",
        headers={
            **headers(ANA),
            "x-forwarded-email": person.removeprefix("user:"),
            "x-forwarded-user": f"{user}@456",
            "x-forwarded-access-token": "token-" + person,
        },
        json={
            "inputs": {k: {"string": v} for k, v in inputs.items()},
            "key": uuid5(NAMESPACE_URL, operation + str(inputs)).hex
            if inputs
            else None,
        },
    )


async def test_a_group_admits_anybody_in_it_without_being_added(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path / "operator", monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    workspace = Workspace()
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        deployment, app = await started(
            lakebase_fake,
            name,
            tmp_path / "d",
            key_file.read_text(),
            True,
            people=by_group(),
            verifier=workspace.verify,
        )
        await provision_stores(
            deployment, HostedConnection(lakebase_fake.provisioning_dsn(name)), [APP]
        )
        async with running(app()) as client:
            for person, user, note in ((ANA, "1", "n1"), (CAM, "3", "n2")):
                done = await ask(
                    client,
                    person,
                    "add_note",
                    note_id=note,
                    note_owner=f"workspace-user:{user}",
                    note_body="fabricated",
                )
                assert done.status_code == 200, done.text
            assert rows(await ask(client, CAM, "list_notes")) == ["n2"]
            assert rows(await ask(client, ANA, "list_notes")) == ["n1"]
        with psycopg.connect(lakebase_fake.admin + f" dbname={name}") as platform:
            seen, _ = facts(platform)
            admitted = platform.execute(
                q(
                    "SELECT actor FROM batten_store.audit_events"
                    " WHERE operation = 'identity:admitted'"
                )
            ).fetchall()
        assert seen == [("workspace-user:1", "roster"), ("workspace-user:3", "group")]
        assert admitted == [(CAM,)]


def facts(db: psycopg.Connection[Any]) -> tuple[list[Any], list[Any]]:
    seen = db.execute(
        q("SELECT subject, path FROM batten_store.people_seen ORDER BY 1")
    ).fetchall()
    firsts = db.execute(
        q(
            "SELECT frame->'attributes'->>'subject' FROM batten_store.audit_events"
            " WHERE operation = 'identity:first_admission' ORDER BY seq"
        )
    ).fetchall()
    return seen, firsts


async def test_the_key_and_the_declaration_go_together(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path / "operator", monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, admin):
        operator.install_shared(f"--identity-key-file={key_file}")
        key = key_file.read_text()
        _, declared_only = await started(
            lakebase_fake, name, tmp_path / "a", None, True
        )
        with pytest.raises(ValueError, match="needs the identity key"):
            declared_only()
        _, key_only = await started(lakebase_fake, name, tmp_path / "b", key, False)
        with pytest.raises(ValueError, match="only it takes one"):
            key_only()
        deployment, app = await started(lakebase_fake, name, tmp_path / "c", key, True)
        await provision_stores(
            deployment, HostedConnection(lakebase_fake.provisioning_dsn(name)), [APP]
        )
        with psycopg.connect(
            lakebase_fake.admin + f" dbname={name}", autocommit=True
        ) as platform:
            platform.execute(
                sql.SQL(
                    "GRANT USAGE ON SCHEMA {0} TO {1};"
                    " GRANT SELECT ON {0}.umf_identity_keys TO {1}"
                ).format(sql.Identifier(SCHEMA), sql.Identifier(APP))
            )
        with pytest.raises(ValueError, match="can reach the identity keys"):
            async with running(app()):
                pass


async def test_a_key_that_is_not_the_installations_stops_the_start(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path / "operator", monkeypatch, capsys)
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={tmp_path / 'identity-key'}")
        for other in (encode("other", os.urandom(32)), encode("k1", os.urandom(32))):
            deployment, app = await started(
                lakebase_fake, name, tmp_path / "d", other, True
            )
            provisioning = HostedConnection(lakebase_fake.provisioning_dsn(name))
            await provision_stores(deployment, provisioning, [APP])
            with pytest.raises(
                ValueError, match="not one of the installation's"
            ) as refused:
                async with running(app()):
                    pass
            assert other.split(".")[1] not in str(refused.value)


__all__ = ["cohort", "lakebase_fake"]
