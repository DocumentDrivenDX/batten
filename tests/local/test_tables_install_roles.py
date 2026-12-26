from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks import _data_commands
from batten.hosting.databricks._environment import admit
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local import tables
from installation_double import marked
from table_deployment import MEMBERSHIPS, PEOPLE, unseeded
from test_tables_prepare import Operator


@pytest.fixture
def install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> list[str]:
    operator = Operator(tmp_path, monkeypatch, unseeded())
    assert operator.prepare() == 0
    pins = json.loads(capsys.readouterr().out)
    roles = tmp_path / "roles.json"
    roles.write_text(json.dumps({"people": PEOPLE, "memberships": MEMBERSHIPS}))

    @contextmanager
    def connect(*_: Any, **__: Any) -> Generator[None]:
        yield None

    monkeypatch.setattr(_data_commands, "provisioning_dsn", lambda _data: "")
    monkeypatch.setattr(
        _data_commands,
        "provisioning_connection",
        lambda _data: HostedConnection("host=h sslmode=verify-full"),
    )
    marked(monkeypatch, _data_commands)
    monkeypatch.setattr(_data_commands, "connect_once", connect)
    return [
        str(operator.bundle),
        str(operator.release),
        "--login=app_login",
        "--install",
        f"--prepared-migration={operator.migration}",
        f"--binding={operator.binding}",
        f"--artifact-sha256={pins['artifact-sha256']}",
        f"--binding-sha256={pins['binding-sha256']}",
        f"--approve-digest={pins['approve-digest']}",
        f"--config={roles}",
        f"--config-sha256={sha256(roles.read_bytes()).hexdigest()}",
    ]


def refuse_with_existing_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    def install_prepared_tables(*_: Any, adopt_roles: bool, **__: Any) -> None:
        if not adopt_roles:
            raise psycopg.errors.DuplicateObject('role "app_owner" already exists')

    monkeypatch.setattr(tables, "install_prepared_tables", install_prepared_tables)


def test_roles_left_in_the_cluster_are_named_with_the_way_out(
    install: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refuse_with_existing_roles(monkeypatch)
    assert _data_commands.tables_command(install, admit) == 2
    said = capsys.readouterr().out
    assert said.startswith("tables-migrate refused: ")
    assert 'role "app_owner" already exists' in said
    assert "--adopt-roles" in said
    assert "Traceback" not in said


def test_the_same_roles_are_adopted_when_asked(
    install: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refuse_with_existing_roles(monkeypatch)
    capsys.readouterr()
    code = _data_commands.tables_command([*install, "--adopt-roles"], admit)
    assert code == 0
