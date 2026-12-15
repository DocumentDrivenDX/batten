"""CONTRACT-033 conformance 7 and CONTRACT-032 conformance 4 on Tether's PostgreSQL store.

The schema is provisioned by one role and the host runs as another that owns nothing in it.
A child process approves a `decide`, applies it and is killed inside the call. A new runtime
on the same store recovers the turn as `interrupted`; resuming it reruns the call with the
same key, and the row has changed once."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import psycopg
import pytest
from agent_support import (
    FileDesk,
    Frames,
    agent_runtime,
    agent_settings,
    desk_host,
    postgres_storage,
)
from batten.contracts import Actor
from batten.tether import provision_agent_store, tether_actor
from pgsupport import LOGIN, PROVISIONER, PgServer, q
from tether.client import ModelResponse
from tether.models.testing import ScriptedModel

pytestmark = pytest.mark.integration

SCHEMA = "batten_agent"
ALEX = Actor("alex", "cookie-a")
CHILD = Path(__file__).with_name("agent_process.py")
ROOT = Path(__file__).resolve().parents[2]


def child_path() -> list[str]:
    """The child's import path: pytest's configured `pythonpath` plus this directory."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    paths = config["tool"]["pytest"]["ini_options"]["pythonpath"]
    return [str(ROOT / p) for p in paths] + [str(CHILD.parent)]


async def wait_for(
    path: Path, process: subprocess.Popen[bytes], seconds: float
) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if process.poll() is not None:
            raise AssertionError(f"child exited {process.returncode}")
        if time.monotonic() > deadline:
            raise AssertionError("child never reached the call")
        await asyncio.sleep(0.1)


async def test_a_killed_turn_recovers_interrupted_and_resumes_with_the_same_key(
    pg_server: PgServer, tmp_path: Path
) -> None:
    database = "agent_" + os.urandom(4).hex()
    pg_server.execute(q(f"CREATE DATABASE {database}"))
    pg_server.execute(q(f"GRANT CREATE ON DATABASE {database} TO {PROVISIONER}"))
    # The provisioning identity owns and migrates the schema; the host runs as a role that
    # owns nothing in it (ADR-021).
    await provision_agent_store(
        pg_server.conninfo(PROVISIONER, database), runtime_role=LOGIN, schema=SCHEMA
    )
    conninfo = pg_server.conninfo(LOGIN, database)
    desk_file, session_file = tmp_path / "desk.json", tmp_path / "session"
    sentinel = tmp_path / "applied"
    seeded = FileDesk(desk_file)
    seeded.add("sam", "Fabricated laptop request")
    seeded.save()

    env = {"PYTHONPATH": os.pathsep.join(child_path())}
    arguments = [conninfo, SCHEMA, str(desk_file), str(session_file), str(sentinel)]
    child = subprocess.Popen([sys.executable, str(CHILD), *arguments], env=env)
    try:
        await wait_for(sentinel, child, 60)
    finally:
        child.kill()
        child.wait()
    session_id = session_file.read_text()

    desk = FileDesk(desk_file)
    assert desk.changes == 1
    (key,) = desk.recorded
    await asyncio.sleep(1.5)  # the killed process's lease expires

    frames = Frames()
    host = await desk_host(desk, frames, ["alex", "sam"])
    model = ScriptedModel([ModelResponse(content="Decided.", finish_reason="stop")])
    async with postgres_storage(conninfo, SCHEMA) as resources:
        recovered = await resources.recover_owner(tether_actor(ALEX))
        assert [r.session_id for r in recovered] == [session_id]
        settings = agent_settings(approval="manual")
        async with agent_runtime(
            host, frames, model, settings, storage=resources.storage
        ) as runtime:
            client = runtime.client(ALEX)
            assert (await client.get(session_id)).summary.status == "interrupted"
            result = await (await client.resume(session_id)).result()
            assert result.stop_reason == "final"
    decides = [c for c in desk.calls if c.operation == "decide"]
    assert [c.key for c in decides] == [key]
    assert desk.changes == 1


async def test_the_runtime_role_cannot_migrate_or_change_the_schema(
    pg_server: PgServer,
) -> None:
    database = "agent_" + os.urandom(4).hex()
    pg_server.execute(q(f"CREATE DATABASE {database}"))
    pg_server.execute(q(f"GRANT CREATE ON DATABASE {database} TO {PROVISIONER}"))
    await provision_agent_store(
        pg_server.conninfo(PROVISIONER, database), runtime_role=LOGIN, schema=SCHEMA
    )
    with pytest.raises(Exception):  # Tether reports the refused DDL as commit_unknown
        await provision_agent_store(
            pg_server.conninfo(LOGIN, database), runtime_role=LOGIN, schema="other"
        )
    with psycopg.connect(pg_server.conninfo("postgres", database)) as admin:
        owners = admin.execute(
            q(
                "SELECT nspname, pg_get_userbyid(nspowner) FROM pg_namespace"
                " WHERE nspname IN ('batten_agent', 'other')"
            )
        ).fetchall()
    assert owners == [(SCHEMA, PROVISIONER)]
    async with postgres_storage(
        pg_server.conninfo(LOGIN, database), SCHEMA
    ) as resources:
        assert resources.storage is not None
