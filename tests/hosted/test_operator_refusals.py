"""An operator command that cannot log in says so in a code and exits with status 2. The
server's own text names a login and a host, so it is never printed."""

from __future__ import annotations

import logging
import sys
from base64 import b64encode
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks import _data_commands
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.lakebase import LakebaseError
from batten.tether import agent_store
from batten.umf_postgres.hosted import HostedConnection
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, PROVISIONER, LakebaseFake

pytestmark = pytest.mark.integration

PROVISION = ["bundle", "deployment", "--provision", APP]
REJECTED = "refused: database_login_rejected\n"


class Provider:
    def provision(self, dsn: str, *_: object, **__: object) -> None:
        psycopg.connect(dsn).close()


@contextmanager
def stage(*_: object) -> Generator[tuple[Provider, None]]:
    yield Provider(), None


def stopped(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    data: DataBinding,
    **admits: object,
) -> str:
    """What the command prints as it leaves with status 2."""
    admitted = SimpleNamespace(**{"stores": None, "data": data, **admits})
    monkeypatch.setattr(command, "admit", lambda *_: admitted)
    monkeypatch.setattr(_data_commands, "stage", stage)
    monkeypatch.setattr(command, "stage", stage)
    monkeypatch.setattr(sys, "argv", ["batten-databricks", *argv])
    with pytest.raises(SystemExit) as left:
        command.main()
    assert left.value.code == 2
    printed = capsys.readouterr()
    assert printed.out == ""
    return printed.err


def tables(tmp_path: Path) -> list[str]:
    config = tmp_path / "config.json"
    config.write_text('{"model": "model.json"}')
    given = ["bundle", "deployment", "--login", APP, "--plan", "--config", str(config)]
    return ["tables-migrate", *given]


def test_a_rejected_login_is_a_code(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with lakebase_fake.database() as name:
        wrong = lakebase_fake.conninfo(name, APP) + " password=fabricated-wrong"
        monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", wrong)
        provision = stopped(monkeypatch, capsys, PROVISION, DataBinding())
        migrate = stopped(monkeypatch, capsys, tables(tmp_path), DataBinding(HOSTED))
    assert provision == f"deployment {REJECTED}"
    assert migrate == f"tables-migrate {REJECTED}"


def test_a_server_that_does_not_answer_is_a_code(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    away = lakebase_fake.conninfo("nowhere", APP, port=1) + " password=fabricated"
    monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", away)
    for argv, data in (
        (PROVISION, DataBinding()),
        (tables(tmp_path), DataBinding(HOSTED)),
    ):
        said = stopped(monkeypatch, capsys, argv, data)
        assert said.endswith("stopped: database_unavailable (no SQLSTATE)\n")


def test_a_password_that_cannot_be_minted_is_a_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def mint() -> str:
        raise LakebaseError

    def admin(*_: Any) -> HostedConnection:
        return HostedConnection("host=db.test sslmode=verify-full", mint)

    monkeypatch.setattr(_data_commands, "provisioning_connection", admin)
    monkeypatch.setattr(
        _data_commands, "provisioning_dsn", lambda _data: admin().fresh_dsn()
    )
    refused = "refused: credential_unavailable\n"
    provision = stopped(monkeypatch, capsys, PROVISION, DataBinding())
    assert provision == f"deployment {refused}"
    migrate = stopped(monkeypatch, capsys, tables(tmp_path), DataBinding(HOSTED))
    assert migrate == f"tables-migrate {refused}"


STORES = StoresPlan("batten_store", ("permissions",), agent_schema="batten_agent")
ARTIFACT = SimpleNamespace(id="example.app")


def said_nothing_native(
    fake: LakebaseFake, caplog: pytest.LogCaptureFixture, user: str = APP
) -> None:
    for text in (fake.host, "127.0.0.1", user, "authentication", "FATAL"):
        assert text not in caplog.text


@pytest.mark.parametrize("name", ["permissions", "job"])
def test_a_rejected_pooled_login_is_a_code_in_the_log_too(
    name: str,
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def principal(*_: object) -> None: ...

    caplog.set_level(logging.DEBUG, "psycopg.pool")
    argv = {
        "permissions": ["permissions", "list"],
        "job": [
            "job",
            "bundle",
            "deployment",
            "--function",
            "submit",
            "--run-key",
            "r",
        ],
    }[name]
    monkeypatch.setattr(command, "check_principal", principal)
    monkeypatch.setenv("BATTEN_AUDIT_DIRECTORY", str(tmp_path / "audit"))
    monkeypatch.setenv("BATTEN_LEDGER_KEY", b64encode(b"k" * 32).decode())
    with lakebase_fake.database() as database:
        wrong = lakebase_fake.conninfo(database, APP) + " password=fabricated-wrong"
        monkeypatch.setenv("BATTEN_DATABASE_URL", wrong)
        said = stopped(
            monkeypatch,
            capsys,
            argv,
            DataBinding(),
            stores=STORES,
            artifact=ARTIFACT,
            jobs=object(),
            composed=False,
            hooks=None,
        )
    assert said == f"{name} {REJECTED}"
    assert "error connecting in 'batten.store': database_login_rejected" in caplog.text
    said_nothing_native(lakebase_fake, caplog)


async def test_the_agent_pool_logs_no_server_text(
    lakebase_fake: LakebaseFake, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, "psycopg.pool")
    with lakebase_fake.database() as name:
        wrong = lakebase_fake.conninfo(name, APP) + " password=fabricated-wrong"
        with pytest.raises(ValueError, match="agent store refused") as refused:
            async with agent_store(wrong):
                pytest.fail("the store opened")
    assert APP not in str(refused.value)
    assert "error connecting in 'batten.agent': database_unavailable" in caplog.text
    said_nothing_native(lakebase_fake, caplog)


@pytest.mark.parametrize("accepted", [1, 2])
def test_a_login_rejected_after_provisioning_began_is_a_code(
    accepted: int,
    lakebase_fake: LakebaseFake,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The stores schema connects second and the agent schema third, each with a new password."""
    caplog.set_level(logging.DEBUG, "psycopg.pool")
    with lakebase_fake.database() as name, lakebase_fake.provisioner() as credentials:
        asked: list[int] = []

        def password() -> str:
            asked.append(1)
            right = len(asked) <= accepted
            return credentials.password_sync() if right else "fabricated-wrong"

        admin = HostedConnection(lakebase_fake.conninfo(name, PROVISIONER), password)
        monkeypatch.setattr(
            _data_commands, "provisioning_connection", lambda _data: admin
        )
        said = stopped(
            monkeypatch,
            capsys,
            PROVISION,
            DataBinding(),
            stores=STORES,
            artifact=ARTIFACT,
        )
    assert said == f"deployment {REJECTED}"
    assert len(asked) == accepted + 1
    said_nothing_native(lakebase_fake, caplog, PROVISIONER)


__all__ = ["lakebase_fake"]  # the fixture, imported from hosted_fixtures
