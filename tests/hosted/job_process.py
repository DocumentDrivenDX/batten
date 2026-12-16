"""Runs a place's job in this process, and answers its permission requests. Fabricated people
and principal."""

from __future__ import annotations

import json
from typing import Any

import pytest
from batten.hosting.databricks import _job_command
from batten.hosting.databricks._documents import digest
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.umf_postgres.hosted_tables import HostedTables
from job_release import SP_ID
from prepare_databricks_app import OWN_BUNDLE
from table_deployment import RESOURCE
from test_served_tables import KEY, Place, running

OPERATOR = Approver("ops", frozenset({"operator"}))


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
