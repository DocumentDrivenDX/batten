"""A host that cannot log in as it starts leaves with status 2 and a code, and neither its log
nor its last line holds the server's own text."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from batten.hosting.databricks import approval
from batten.hosting.databricks._agent_store import opened_agent_store
from batten.hosting.databricks._relational import DataBinding
from batten.hosting.databricks._server import serve
from batten.hosting.databricks._stores import store_family
from batten.umf_postgres.hosted import HostedConnection
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake, free_port
from refusals import ARTIFACT, REJECTED, STORES, WRONG, said_nothing_native
from starlette.applications import Starlette

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("pool", ["stores", "agents", "worker"])
def test_a_host_that_cannot_log_in_as_it_starts_leaves_with_a_code(
    pool: str,
    lakebase_fake: LakebaseFake,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with lakebase_fake.database() as name:
        wrong = HostedConnection(lakebase_fake.conninfo(name, APP) + WRONG)
        deployment: Any = SimpleNamespace(
            stores=STORES, data=DataBinding(), artifact=ARTIFACT
        )

        @asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
            if pool == "stores":
                async with store_family(deployment, wrong.conninfo):
                    yield
            elif pool == "agents":
                async with opened_agent_store(deployment, wrong, 2):
                    yield
            else:
                await (await wrong.aconnect()).close()
                yield

        with pytest.raises(SystemExit) as left:
            serve(Starlette(lifespan=lifespan), free_port())
    assert left.value.code == 2
    printed = capsys.readouterr()
    assert printed.err.endswith(f"deployment {REJECTED}")
    said_nothing_native(lakebase_fake, caplog.text + printed.err + printed.out)


def test_the_approval_app_leaves_with_a_code(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    table = (
        b'{"approvers": {"user:ana@example.com": {"id": "1@2", "roles": ["operator"]}}}'
    )
    (tmp_path / "approvers.json").write_bytes(table)
    with lakebase_fake.database() as name:
        for variable, value in {
            "DATABRICKS_HOST": "https://workspace.example.org",
            "BATTEN_IDENTITY_VERIFICATION": "headers",
            "BATTEN_APPROVERS_FILE": str(tmp_path / "approvers.json"),
            "BATTEN_APPROVERS_SHA256": sha256(table).hexdigest(),
            "BATTEN_APP_ORIGIN": "https://approvals.example.org",
            "BATTEN_AUDIT_DIRECTORY": str(tmp_path / "audit"),
            "BATTEN_LEDGER_KEY": b64encode(b"k" * 32).decode(),
            "BATTEN_STORE_SCHEMA": "batten_store",
            "BATTEN_DATABASE_URL": lakebase_fake.conninfo(name, APP) + WRONG,
            "DATABRICKS_APP_PORT": str(free_port()),
        }.items():
            monkeypatch.setenv(variable, value)
        with pytest.raises(SystemExit) as left:
            approval.main()
    assert left.value.code == 2
    printed = capsys.readouterr()
    assert printed.err.endswith(f"deployment {REJECTED}")
    said_nothing_native(lakebase_fake, printed.err + printed.out)


def test_another_failed_start_keeps_the_servers_own_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        raise ValueError("fabricated")
        yield

    with pytest.raises(SystemExit) as left:
        serve(Starlette(lifespan=lifespan), free_port())
    assert left.value.code == 3
    assert "deployment " not in capsys.readouterr().err


__all__ = ["lakebase_fake"]
