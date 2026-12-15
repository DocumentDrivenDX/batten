"""An operator command that cannot log in says so in a code and exits with status 2. The
server's own text names a login and a host, so it is never printed."""

from __future__ import annotations

import sys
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
from batten.lakebase import LakebaseError
from batten.umf_postgres.hosted import HostedConnection
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake

pytestmark = pytest.mark.integration

PROVISION = ["bundle", "deployment", "--provision", APP]
REJECTED = "refused: database_login_rejected\n"


class Provider:
    def provision(self, dsn: str, *_: object, **__: object) -> None:
        psycopg.connect(dsn)


@contextmanager
def stage(*_: object) -> Generator[tuple[Provider, None]]:
    yield Provider(), None


def stopped(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    data: DataBinding,
) -> str:
    """What the command prints as it leaves with status 2."""
    admitted = SimpleNamespace(stores=None, data=data)
    monkeypatch.setattr(command, "admit", lambda *_: admitted)
    monkeypatch.setattr(_data_commands, "stage", stage)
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


__all__ = ["lakebase_fake"]  # the fixture, imported from hosted_fixtures
