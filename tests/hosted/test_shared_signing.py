from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest
from batten.contracts import Actor, AuditFacts, audit_facts, audited
from batten.tables.batch import parse_batch_tables
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.signing import encode, fingerprint, identity_signer, person
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from psycopg import sql
from table_deployment import unseeded
from test_shared_install import SharedOperator, operator_database
from test_tables_install import Operator
from umf_access import unified
from umf_access.unified import SessionError
from umf_access.unified.signed_identity import IdentitySigner, IdentityStatement

pytestmark = pytest.mark.integration

ROBIN, SAGE = "workspace-user:1001", "invited:" + "c" * 32
OTHER_LOGIN = "batten_other_login"
PEOPLE = {"user:robin@example.org": ROBIN, "user:sage@example.org": SAGE}


class Everyone:
    async def check(self, actor: Actor, operation: str) -> bool:
        return True


def identify(actor: Actor) -> IdentityStatement | None:
    subject = PEOPLE.get(actor.subject)
    return person(subject, ["member"]) if subject else None


def hosted(fake: LakebaseFake, name: str) -> HostedConnection:
    credentials = fake.credentials()
    return HostedConnection(
        fake.conninfo(name, APP), credentials.password_sync, credentials.invalidate
    )


async def run(
    tables: HostedTables,
    who: str,
    operation: str,
    key: str | None = None,
    **inputs: str,
) -> Mapping[str, Any]:
    return await tables.provider.execute(
        Actor(who),
        operation,
        {name: {"string": value} for name, value in inputs.items()},
        key=key,
        phase="invoke",
        mutation=key is not None,
    )


def rows(answer: Mapping[str, Any]) -> list[str]:
    assert "error" not in answer, answer
    return [
        row["note_id"] for row in cast("list[dict[str, str]]", answer["table"]["rows"])
    ]


def test_each_call_is_signed_for_its_person(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path, monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        signer, _ = identity_signer(key_file.read_text())

        async def scenario() -> None:
            tables = HostedTables(
                hosted(lakebase_fake, name),
                operator.model(1),
                Everyone(),
                os.urandom(64),
                parse_batch_tables({"reads": ["list_notes"]}),
                signer=signer,
                identify=identify,
            )
            await tables.open()
            try:
                robin = "user:robin@example.org"
                with audited(AuditFacts()):
                    first = await run(
                        tables,
                        robin,
                        "add_note",
                        "w1",
                        note_id="n1",
                        note_owner=ROBIN,
                        note_body="fabricated",
                    )
                    facts = audit_facts()
                    assert facts is not None and facts.attributes == {"subject": ROBIN}
                assert "error" not in first, first
                again = await run(
                    tables,
                    robin,
                    "add_note",
                    "w1",
                    note_id="n1",
                    note_owner=ROBIN,
                    note_body="fabricated",
                )
                assert again["table"]["status"] == "recovered"
                sage = "user:sage@example.org"
                taken = await run(
                    tables,
                    sage,
                    "add_note",
                    "w1",
                    note_id="n2",
                    note_owner=SAGE,
                    note_body="fabricated",
                )
                assert "error" not in taken, taken
                posed = await run(
                    tables,
                    sage,
                    "add_note",
                    "w2",
                    note_id="n3",
                    note_owner=ROBIN,
                    note_body="fabricated",
                )
                assert "error" in posed
                assert rows(await run(tables, robin, "list_notes")) == ["n1"]
                assert rows(await run(tables, sage, "list_notes")) == ["n2"]
                stranger = await run(tables, "user:other@example.org", "list_notes")
                assert stranger == {"error": {"code": "DENIED"}}
                with audited(AuditFacts()):
                    every = await tables.batch.execute(
                        "list_notes", {}, key=None, mutation=False
                    )
                    facts = audit_facts()
                    assert facts is not None
                    assert facts.attributes == {"subject": "application"}
                assert rows(every) == ["n1", "n2"]
            finally:
                await tables.aclose()

        asyncio.run(scenario())


def test_a_shared_installation_opens_only_with_its_key(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    operator = SharedOperator(tmp_path, monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        signer, _ = identity_signer(key_file.read_text())

        def opened(key: IdentitySigner | None) -> None:
            tables = HostedTables(
                hosted(lakebase_fake, name),
                operator.model(1),
                Everyone(),
                os.urandom(64),
                signer=key,
                identify=identify if key else None,
            )

            async def scenario() -> None:
                try:
                    await tables.open()
                finally:
                    await tables.aclose()

            asyncio.run(scenario())

        with pytest.raises(ValueError, match="needs the host's identity key"):
            opened(None)
        with pytest.raises(ValueError, match="not one of the installation's"):
            opened(IdentitySigner(signer.key_id, os.urandom(32)))
        with pytest.raises(ValueError, match="not one of the installation's"):
            opened(IdentitySigner("kother", signer.key))
        caplog.clear()
        with caplog.at_level(logging.INFO, "batten.umf_postgres.hosted_tables"):
            opened(signer)
        secret = key_file.read_text().strip()
        logged = [r.getMessage() for r in caplog.records]
        assert logged == [
            f"signing as identity key {signer.key_id}, fingerprint {fingerprint(signer.key)}"
        ]
        assert secret.split(".")[1] not in " ".join(logged)


class Refusal(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.sqlstate = "28000"
        self.diag = SimpleNamespace(message_primary=message)


def test_a_start_refusal_is_named_by_the_cause_the_database_states(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path, monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        signer, _ = identity_signer(key_file.read_text())

        def opened(message: str) -> None:
            async def observe(*_: object) -> None:
                raise SessionError("refused") from Refusal(message)

            monkeypatch.setattr(unified, "observe_table_head_async", observe)
            tables = HostedTables(
                hosted(lakebase_fake, name),
                operator.model(1),
                Everyone(),
                os.urandom(64),
                signer=signer,
                identify=identify,
            )

            async def scenario() -> None:
                try:
                    await tables.open()
                finally:
                    await tables.aclose()

            asyncio.run(scenario())

        with pytest.raises(ValueError, match="not one of the installation's"):
            opened("umf identity refused: not-signed")
        with pytest.raises(ValueError, match="clock agrees with the database's"):
            opened("umf identity refused: expired")
        for other in ("umf identity refused: wrong-schema", "deadlock detected"):
            with pytest.raises(SessionError, match="refused") as passed:
                opened(other)
            assert isinstance(passed.value.__cause__, Refusal)


def test_the_right_key_on_another_login_is_not_called_a_wrong_key(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path, monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    other = sql.Identifier(OTHER_LOGIN)
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        operator.install_shared(f"--identity-key-file={key_file}")
        signer, _ = identity_signer(key_file.read_text())
        with psycopg.connect(lakebase_fake.admin, autocommit=True) as db:
            db.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'fabricated'").format(other)
            )
            db.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(APP), other))
        try:
            tables = HostedTables(
                HostedConnection(
                    lakebase_fake.conninfo(name, OTHER_LOGIN) + " password=fabricated"
                ),
                operator.model(1),
                Everyone(),
                os.urandom(64),
                signer=signer,
                identify=identify,
            )

            async def scenario() -> None:
                try:
                    await tables.open()
                finally:
                    await tables.aclose()

            with pytest.raises(
                ValueError, match="not the installation's identity host"
            ):
                asyncio.run(scenario())
        finally:
            with psycopg.connect(lakebase_fake.admin, autocommit=True) as db:
                db.execute(sql.SQL("DROP ROLE {}").format(other))


def test_a_per_person_installation_refuses_a_key(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = Operator(tmp_path, monkeypatch, capsys, unseeded())
    with operator_database(lakebase_fake, monkeypatch) as (name, _):
        pins = operator.prepare(1)
        pins["config-sha256"] = sha256(operator.roles.read_bytes()).hexdigest()
        operator.migrate(
            1, "--install", f"--config={operator.roles}", *operator.files(1), pins=pins
        )
        signer, _ = identity_signer(encode("k1", os.urandom(32)))
        tables = HostedTables(
            hosted(lakebase_fake, name),
            operator.model(1),
            Everyone(),
            os.urandom(64),
            signer=signer,
            identify=identify,
        )
        with pytest.raises(ValueError, match="shared installation only"):
            asyncio.run(tables.open())


__all__ = ["lakebase_fake"]
