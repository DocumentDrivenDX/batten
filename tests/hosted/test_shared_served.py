"""The Databricks host on a shared table installation (SD-035 3.7): it signs each call with the
key the installation wrote, records each person's first admission and refuses to start without
the key, or with a key and no shared installation. Fabricated people; no workspace."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.databricks._stores import provision_stores
from batten.lakebase import LakebasePin
from batten.umf_postgres.hosted import HostedConnection
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, ENDPOINT, LakebaseFake
from pgsupport import q
from psycopg import sql
from shared_person_model import SCHEMA, model
from table_deployment import ANA, BEN, ORIGIN, SUBJECTS, roster, table_deployment
from test_served_tables import KEY, STORES, cohort, post, running
from test_shared_install import AUTHORIZATION, SharedOperator, operator_database

pytestmark = pytest.mark.integration


def members() -> dict[str, object]:
    return {**roster(), "roles": [{"role": "member", "principals": list(SUBJECTS)}]}


def permanent(person: str) -> str:
    return "workspace-user:" + SUBJECTS[person].split("@")[0]


async def started(
    fake: LakebaseFake, database: str, path: Path, key: str | None, shared: bool
) -> Any:
    deployment = table_deployment(
        path,
        DataBinding(HOSTED, LakebasePin(fake.host, database, ENDPOINT), shared=shared),
        authorization=AUTHORIZATION,
        people=members(),
        source=json.dumps(model()).encode(),
        stores={"stores": STORES, "messaging": []},
    )[0]
    credentials = fake.credentials()
    connection = HostedConnection(
        fake.conninfo(database, APP), credentials.password_sync, credentials.invalidate
    )
    return deployment, lambda: create_app(
        deployment,
        connection,
        origin=ORIGIN,
        audit=path / "audit",
        ledger_key=KEY,
        host_material=os.urandom(64),
        identity_key=key,
    )


def rows(answer: Any) -> list[str]:
    assert answer.status_code == 200, answer.text
    return [row["note_id"] for row in answer.json()["result"]["rows"]]


async def test_the_host_signs_each_person_and_records_their_first_admission(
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
        deployment, app = await started(lakebase_fake, name, tmp_path / "d", key, True)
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


__all__ = ["cohort", "lakebase_fake"]
