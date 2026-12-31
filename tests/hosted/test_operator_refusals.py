from __future__ import annotations

import asyncio
import logging
import sys
from base64 import b64encode
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from traceback import format_exception
from types import SimpleNamespace
from typing import Any

import pytest
from _release import without_tables
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks import (
    _data_commands,
    _graph,
    _job_command,
    _platform_cli,
)
from batten.hosting.databricks._agent_store import (
    provision_agent_schema,
)
from batten.hosting.databricks._relational import (
    HOSTED,
    DataBinding,
)
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.lakebase import LakebaseError, LakebasePin
from batten.tether import AgentStoreUnavailable, agent_store
from batten.umf_postgres.hosted import (
    DatabaseUnreachable,
    HostedConnection,
)
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, ENDPOINT, PROVISIONER, LakebaseFake
from refusals import ARTIFACT, REJECTED, STORES, WRONG, said_nothing_native

pytestmark = pytest.mark.integration

STORES_MIGRATE = ["stores-migrate", "bundle", "deployment", "--login", APP]
STORED: dict[str, object] = {"stores": STORES, "artifact": ARTIFACT}


class Provider:
    pass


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
    given = {
        "stores": None,
        "data": data,
        "resource": "postgres:fabricated",
        "environment_sha256": "e" * 64,
    }
    admitted = SimpleNamespace(**{**given, **admits})
    for module in (command, _job_command):
        monkeypatch.setattr(module, "admit", lambda *_: admitted)
    monkeypatch.setattr(command, "admit_operator", lambda *_: admitted)
    without_tables(monkeypatch, _job_command, stage)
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
        stores = stopped(monkeypatch, capsys, STORES_MIGRATE, DataBinding(), **STORED)
        migrate = stopped(monkeypatch, capsys, tables(tmp_path), DataBinding(HOSTED))
    assert stores == f"stores-migrate {REJECTED}"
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
        (STORES_MIGRATE, DataBinding()),
        (tables(tmp_path), DataBinding(HOSTED)),
    ):
        said = stopped(monkeypatch, capsys, argv, data, **STORED)
        assert said.endswith("stopped: database_unavailable (no SQLSTATE)\n")


def test_a_password_that_cannot_be_minted_is_a_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def mint() -> str:
        raise LakebaseError

    def admin(*_: Any) -> HostedConnection:
        return HostedConnection("host=db.test sslmode=verify-full", mint)

    for module in (command, _data_commands):
        monkeypatch.setattr(module, "provisioning_connection", admin)
    monkeypatch.setattr(
        _data_commands, "provisioning_dsn", lambda _data: admin().fresh_dsn()
    )
    refused = "refused: credential_unavailable\n"
    stores = stopped(monkeypatch, capsys, STORES_MIGRATE, DataBinding(), **STORED)
    assert stores == f"stores-migrate {refused}"
    migrate = stopped(monkeypatch, capsys, tables(tmp_path), DataBinding(HOSTED))
    assert migrate == f"tables-migrate {refused}"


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
        "permissions": ["permissions", "list", "bundle", "deployment"],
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
    monkeypatch.setattr(_job_command, "check_principal", principal)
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
            jobs=SimpleNamespace(scheduled=False, run_as="job", functions=frozenset()),
            composed=False,
            own_operations=False,
            identities={"job": {"id": "job", "roles": []}},
            invitations=None,
            grants={},
            hooks=None,
        )
    assert said == f"{name} {REJECTED}"
    if name == "job":
        assert (
            "error connecting in 'batten.store': database_login_rejected" in caplog.text
        )
    said_nothing_native(lakebase_fake, caplog.text)


def after(
    accepted: int, right: Callable[[], str]
) -> tuple[Callable[[], str], list[int]]:
    asked: list[int] = []

    def password() -> str:
        asked.append(1)
        return right() if len(asked) <= accepted else "fabricated-wrong"

    return password, asked


@pytest.mark.parametrize(
    ("accepted", "agents"),
    [(0, True), (1, True), (2, True), (3, True), (0, False), (1, False), (2, False)],
)
def test_any_provisioning_connection_can_be_the_rejected_one(
    accepted: int,
    agents: bool,
    lakebase_fake: LakebaseFake,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, "psycopg.pool")
    with lakebase_fake.database() as name, lakebase_fake.provisioner() as credentials:
        password, asked = after(accepted, credentials.password_sync)
        admin = HostedConnection(lakebase_fake.conninfo(name, PROVISIONER), password)
        monkeypatch.setattr(command, "provisioning_connection", lambda _data: admin)
        pin = LakebasePin(lakebase_fake.host, name, ENDPOINT)
        said = stopped(
            monkeypatch,
            capsys,
            STORES_MIGRATE,
            DataBinding(HOSTED, pin),
            stores=STORES if agents else replace(STORES, agent_schema=None),
            artifact=ARTIFACT,
        )
    assert said == f"stores-migrate {REJECTED}"
    assert len(asked) > accepted
    if (accepted, agents) == (2, True):
        assert len(asked) > 3
        assert "error connecting in 'batten.agent': database_login" in caplog.text
    said_nothing_native(lakebase_fake, caplog.text, PROVISIONER)


async def test_the_agent_pool_recovers_when_a_later_attempt_is_accepted(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name, lakebase_fake.provisioner() as credentials:
        asked: list[int] = []

        def password() -> str:
            asked.append(1)
            return (
                "fabricated-wrong" if len(asked) == 1 else credentials.password_sync()
            )

        admin = HostedConnection(lakebase_fake.conninfo(name, PROVISIONER), password)
        pin = LakebasePin(lakebase_fake.host, name, ENDPOINT)
        data = DataBinding(HOSTED, pin)
        deployment: Any = SimpleNamespace(stores=STORES, data=data)
        await provision_agent_schema(deployment, admin, [APP])
        assert len(asked) > 1


async def test_the_agent_store_names_no_server_text_without_a_host(
    lakebase_fake: LakebaseFake, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, "psycopg.pool")
    with lakebase_fake.database() as name:
        wrong = lakebase_fake.conninfo(name, APP) + WRONG
        with pytest.raises(AgentStoreUnavailable) as refused:
            async with agent_store(wrong):
                pytest.fail("the store opened")
    assert refused.value.code == "database_unavailable (no SQLSTATE)"
    said_nothing_native(lakebase_fake, caplog.text + str(refused.value))


def test_the_retention_command_refuses_alike(
    lakebase_fake: LakebaseFake,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = ["audit-retention", "bundle", "deployment", "--as", "user:ana@example.com"]
    with lakebase_fake.database() as database:
        wrong = lakebase_fake.conninfo(database, APP) + WRONG
        monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", wrong)
        said = stopped(
            monkeypatch,
            capsys,
            [*argv, "--older-than-days", "30"],
            DataBinding(),
            **STORED,
        )
    assert said == f"audit-retention {REJECTED}"


def test_the_platform_command_refuses_alike(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    for name in ("parse_manifest", "read_sources", "operator_from", "rest_over_cli"):
        monkeypatch.setattr(_platform_cli, name, lambda *_: None)
    monkeypatch.setattr(
        _platform_cli,
        "arguments",
        lambda _argv: SimpleNamespace(
            bundle=tmp_path, deployment=tmp_path, sources=None, operator=None
        ),
    )
    for name in ("PLATFORM_KEY", "PLATFORM_DATABASE_URL"):
        monkeypatch.setenv(f"BATTEN_{name}", "a2V5")
    monkeypatch.setenv("DATABRICKS_CONFIG_PROFILE", "fabricated")
    monkeypatch.setenv("DATABRICKS_HOST", "https://workspace.example.org")
    with lakebase_fake.database() as database:
        wrong = lakebase_fake.conninfo(database, APP) + WRONG
        monkeypatch.setenv("BATTEN_PLATFORM_DATABASE_URL", wrong)
        said = stopped(
            monkeypatch,
            capsys,
            ["platform"],
            DataBinding(),
            stores=StoresPlan("batten_store", ("platform",)),
            artifact=ARTIFACT,
            settings={"platform_assets": {}},
        )
    assert said == f"platform {REJECTED}"
    said_nothing_native(lakebase_fake, caplog.text)


def test_every_single_connection_fails_with_a_code(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        wrong = lakebase_fake.conninfo(name, APP) + WRONG
        steps: dict[str, Callable[[], object]] = {
            "graph": lambda: _graph.connect_once(wrong, password="fabricated"),
            "tables": lambda: asyncio.run(HostedConnection(wrong).aconnect()),
        }
        for step, run in steps.items():
            with pytest.raises(DatabaseUnreachable) as refused:
                run()
            shown = "".join(format_exception(refused.value))
            assert refused.value.code == "database_login_rejected", step
            said_nothing_native(lakebase_fake, shown)


__all__ = ["lakebase_fake"]
