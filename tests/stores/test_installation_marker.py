from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import psycopg
import pytest
from batten.hosting.databricks import _permissions_cli as permissions
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks._installation import (
    Mode,
    Session,
    check_installation,
    operator_session,
    record_release,
)
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.umf_postgres.hosted import HostedConnection
from pgsupport import LOGIN, SCHEMA, PgServer
from psycopg import sql

pytestmark = pytest.mark.integration
DIGEST = "e" * 64
DOCUMENTS = (Path("app.bab"), Path("deployment"))


def documents(resource: str = "postgres:one", revision: str = "r1") -> Deployment:
    return cast(
        Deployment,
        SimpleNamespace(
            resource=resource,
            artifact=SimpleNamespace(id="desk", digest=revision),
            environment_sha256=DIGEST,
            stores=StoresPlan(SCHEMA, ("permissions",)),
            data=None,
        ),
    )


def reaching(pg: PgServer, database: str, user: str = "postgres") -> HostedConnection:
    def open_it(*_: object, **__: object) -> psycopg.Connection[tuple[object, ...]]:
        return psycopg.connect(pg.conninfo(user, database))

    return HostedConnection("host=db.example.com sslmode=verify-full", opener=open_it)


def session(
    admitted: Deployment, connection: HostedConnection, mode: Mode, **where: str
) -> Session:
    return Session(admitted, connection, mode, where.get("schema"), where.get("ledger"))


@pytest.fixture
def empty(pg_server: PgServer, new_database: Callable[[bool], str]) -> str:
    return new_database(False)


def test_an_unmarked_database_is_refused(pg_server: PgServer, empty: str) -> None:
    with pytest.raises(ValueError, match="installation_unmarked"):
        check_installation(session(documents(), reaching(pg_server, empty), Mode.CHECK))


def test_the_first_install_writes_the_marker_and_a_release_is_then_required(
    pg_server: PgServer, empty: str
) -> None:
    there = reaching(pg_server, empty)
    check_installation(session(documents(), there, Mode.INSTALL))
    check_installation(session(documents(), there, Mode.CHECK))
    with pytest.raises(ValueError, match="installation_mismatch: release"):
        check_installation(session(documents(), there, Mode.RELEASE))
    record_release(session(documents(), there, Mode.INSTALL))
    check_installation(session(documents(), there, Mode.RELEASE))
    with pytest.raises(ValueError, match="installation_mismatch: release"):
        check_installation(session(documents(revision="r2"), there, Mode.RELEASE))


def test_another_resource_is_refused_and_a_second_install_does_not_mark(
    pg_server: PgServer, empty: str
) -> None:
    there = reaching(pg_server, empty)
    check_installation(session(documents(), there, Mode.INSTALL))
    other = documents("postgres:two")
    for mode in (Mode.CHECK, Mode.INSTALL):
        with pytest.raises(ValueError, match="installation_mismatch: resource"):
            check_installation(session(other, there, mode))


def test_a_copy_of_the_database_is_another_database(
    pg_server: PgServer, empty: str, new_database: Callable[[bool], str]
) -> None:
    check_installation(session(documents(), reaching(pg_server, empty), Mode.INSTALL))
    copy = f"copy_{empty}"
    pg_server.execute(
        sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
            sql.Identifier(copy), sql.Identifier(empty)
        )
    )
    try:
        with pytest.raises(ValueError, match="installation_mismatch: database"):
            check_installation(
                session(documents(), reaching(pg_server, copy), Mode.CHECK)
            )
    finally:
        pg_server.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(copy))
        )


def test_the_store_schema_and_the_ledger_are_compared(
    pg_server: PgServer, empty: str
) -> None:
    there = reaching(pg_server, empty)
    check_installation(session(documents(), there, Mode.INSTALL))
    with pytest.raises(ValueError, match="installation_mismatch: store_schema"):
        check_installation(session(documents(), there, Mode.CHECK, schema="other"))
    with pytest.raises(ValueError, match="installation_mismatch: ledger"):
        check_installation(session(documents(), there, Mode.CHECK, ledger="other"))
    check_installation(
        session(documents(), there, Mode.CHECK, schema=SCHEMA, ledger="default")
    )


def test_the_runtime_login_reads_the_marker(pg_server: PgServer, empty: str) -> None:
    marking = session(documents(), reaching(pg_server, empty), Mode.INSTALL)
    check_installation(marking)
    record_release(marking, [LOGIN, "no_such_role"])
    check_installation(
        session(documents(), reaching(pg_server, empty, LOGIN), Mode.RELEASE)
    )


def test_the_session_admits_first_and_checks_before_returning(
    pg_server: PgServer, empty: str
) -> None:
    seen: list[tuple[Path, Path]] = []

    def admit(bundle: Path, deployment: Path) -> Deployment:
        seen.append((bundle, deployment))
        return documents()

    def connect(_: Deployment) -> HostedConnection:
        return reaching(pg_server, empty)

    with pytest.raises(ValueError, match="installation_unmarked"):
        operator_session(*DOCUMENTS, admit, connect)
    assert seen == [DOCUMENTS]
    operator_session(*DOCUMENTS, admit, connect, Mode.INSTALL)
    operator_session(*DOCUMENTS, admit, connect, Mode.CHECK)


def test_the_permissions_command_refuses_a_database_that_is_not_its_own(
    pg_server: PgServer,
    new_database: Callable[[bool], str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    name = new_database(False)
    connection = reaching(pg_server, name)
    reached: list[str] = []

    async def run(
        args: object, dsn: str, keys: object, release: object, password: object
    ) -> int:
        reached.append(name)
        return 0

    monkeypatch.setattr(permissions, "connection_for", lambda _binding: connection)
    monkeypatch.setattr(permissions, "ledger_key", lambda _raw: b"k" * 32)
    monkeypatch.setenv("BATTEN_LEDGER_KEY", "x")
    monkeypatch.setattr(permissions, "run", run)
    here, other = documents(), documents("postgres:two")

    def go(admitted: Deployment, *argv: str) -> tuple[int, str]:
        code = permissions.permissions_command(
            [argv[0], *map(str, DOCUMENTS), *argv[1:]], lambda *_: admitted
        )
        return code, capsys.readouterr().err

    for command in (["list"], ["approve", "r1", "--as", "user:o@example.com"]):
        code, said = go(here, *command)
        assert (code, "installation_unmarked" in said) == (2, True)
    marking = session(here, connection, Mode.INSTALL)
    check_installation(marking)
    code, said = go(here, "list")
    assert (code, "installation_mismatch: release" in said) == (2, True)
    assert reached == []
    record_release(marking)
    assert go(here, "list") == (0, "")
    code, said = go(other, "list")
    assert (code, "installation_mismatch: resource" in said) == (2, True)
    argv = ["--schema", "elsewhere", "list", *map(str, DOCUMENTS)]
    assert permissions.permissions_command(argv, lambda *_: here) == 2
    assert "installation_mismatch: store_schema" in capsys.readouterr().err
    assert reached == [name]
