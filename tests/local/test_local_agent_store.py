"""The local host's agent store (CONTRACT-033): created by `initialize`, opened by `open`, and
the turns of a killed host recovered as on a deployed one."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from _agent_store_process import MODEL, SCHEMA
from _stream import free_port
from agent_support import Desk, Frames, agent_runtime, agent_settings, desk_host
from approval_desk.cli import application
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.hosting.local._agent_store import LOGIN
from batten.tether import AgentBindingConfig, AgentRuntime
from pgserver.utils import PostmasterInfo
from pgsupport import q
from test_agent_restart_native import child_path
from test_session_scope import AGENT, ALEX
from test_turn_entries import reading, turn
from tether.client import ClientLimits

CHILD = Path(__file__).with_name("_agent_store_process.py")
HUNG = 60


def desk(
    path: Path, schema: str | None = SCHEMA, limits: ClientLimits | None = None
) -> LocalRuntime:
    assets = path / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "index.html").write_text("<h1>app</h1>")
    (assets / "thumbnail.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    settings = LocalSettings(path / "data", free_port(), 4, 60.0, 65536, 16, 600.0)
    definition = replace(
        application(MODEL, assets), agent_schema=schema, agent_client_limits=limits
    )
    return LocalRuntime(definition, settings)


def test_a_store_that_could_not_be_used_is_refused_before_anything_is_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="schema of its own"):
        desk(tmp_path, "approval_app")
    monkeypatch.setitem(sys.modules, "batten.tether", None)
    with pytest.raises(ValueError, match="tether extra"):
        desk(tmp_path)
    assert not (tmp_path / "data").exists()


@pytest.mark.integration
async def test_init_creates_the_store_and_a_second_init_is_harmless(
    tmp_path: Path,
) -> None:
    await desk(tmp_path).initialize()
    with pytest.raises(ValueError, match="already exists"):
        await desk(tmp_path).initialize()
    again = desk(tmp_path)
    await again.provision_agent_store()
    await again.open()
    try:
        assert again.agent_store is not None
        with pytest.raises(ValueError, match="before the local host opens"):
            await again.provision_agent_store()
        with psycopg.connect(again.tables.conninfo("postgres")) as admin:
            owned = admin.execute(
                q(
                    "SELECT count(*) FROM pg_shdepend d JOIN pg_roles r"
                    " ON r.oid = d.refobjid WHERE r.rolname = %s AND d.deptype = 'o'"
                ),
                (LOGIN,),
            ).fetchone()
            flags = admin.execute(
                q("SELECT rolsuper, rolcreaterole FROM pg_roles WHERE rolname = %s"),
                (LOGIN,),
            ).fetchone()
        assert owned == (0,) and flags == (False, False)
    finally:
        await again.aclose()


@pytest.mark.integration
async def test_opening_never_creates_the_store_of_an_older_data_directory(
    tmp_path: Path,
) -> None:
    await desk(tmp_path, None).initialize()
    with pytest.raises(ValueError, match="agent store"):
        await desk(tmp_path).open()
    await desk(tmp_path).provision_agent_store()
    local = desk(tmp_path)
    await local.open()
    assert local.agent_store is not None
    await local.aclose()


@pytest.mark.integration
async def test_a_failed_store_leaves_no_half_initialized_data(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid schema"):
        await desk(tmp_path, "Not A Schema").initialize()
    assert not (tmp_path / "data").exists()


@pytest.fixture
def initialized(tmp_path: Path) -> Generator[Path]:
    """An initialized desk. A killed host leaves its PostgreSQL running; stop it at the end."""
    asyncio.run(desk(tmp_path).initialize())
    yield tmp_path
    running = PostmasterInfo.read_from_pgdata(tmp_path / "data/pgdata")
    if running is not None and running.process is not None and running.is_running():
        running.process.send_signal(signal.SIGINT)
        running.process.wait(HUNG)


@asynccontextmanager
async def host(
    path: Path, mode: str
) -> AsyncGenerator[tuple[asyncio.subprocess.Process, httpx.AsyncClient]]:
    """A running host process, and Blake's browser."""
    port = free_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(CHILD),
        *(str(path / "data"), str(port), str(path / "assets"), mode),
        env={"PYTHONPATH": os.pathsep.join([*child_path(), str(CHILD.parent)])},
        stdout=asyncio.subprocess.PIPE,
    )
    origin = f"http://127.0.0.1:{port}"
    try:
        await said(process, '"ready": true')
        async with httpx.AsyncClient(
            base_url=f"{origin}/apps/approval-desk/api/",
            headers={"origin": origin},
            timeout=HUNG,
        ) as http:
            signed = await http.post("local-session", json={"actor": "blake"})
            assert signed.status_code == 200
            yield process, http
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


async def said(process: asyncio.subprocess.Process, marker: str) -> None:
    assert process.stdout is not None
    async with asyncio.timeout(HUNG):
        async for line in process.stdout:
            if marker in line.decode():
                return
    raise AssertionError(f"the host ended before it said {marker!r}")


async def answer(http: httpx.AsyncClient, method: str, url: str, body: object) -> Any:
    reply = await http.request(method, url, json=body)
    assert reply.status_code < 300, (reply.status_code, reply.text)
    return reply.json()


@pytest.mark.integration
async def test_a_killed_turn_is_interrupted_after_a_restart_and_can_be_resumed(
    initialized: Path,
) -> None:
    async with host(initialized, "silent") as (process, http):
        made = {"request_id": "c1", "spec": "desk-assistant"}
        session = (await answer(http, "POST", "agent/sessions", made))["id"]
        sent = {"request_id": "t1", "text": "What waits?"}
        await answer(http, "POST", f"agent/sessions/{session}/turns", sent)
        await said(process, "turn running")
        process.kill()
        await process.wait()
    running = PostmasterInfo.read_from_pgdata(initialized / "data/pgdata")
    assert running is not None
    with psycopg.connect(running.get_uri()) as admin:  # its 30 seconds have passed
        expired = admin.execute(
            q(
                f"UPDATE {SCHEMA}.sessions SET lease_until = now() - interval '1 second'"
                " WHERE lease_until IS NOT NULL"
            )
        )
        assert expired.rowcount == 1
    async with host(initialized, "answers") as (_, http):
        url = f"agent/sessions/{session}"
        found = await answer(http, "GET", url, None)
        assert found["summary"]["status"] == "interrupted"
        turn = await answer(http, "POST", f"{url}/resume", None)
        async with asyncio.timeout(HUNG):
            while True:
                result = await http.get(f"{url}/turns/{turn['turn_id']}")
                assert result.status_code < 300, result.text
                if result.json():
                    break
                await asyncio.sleep(0.05)
        assert result.json()["stop_reason"] == "final"
        assert result.json()["messages"][-1]["content"] == "Nothing waits for you."


@pytest.mark.integration
async def test_the_store_reads_as_many_entries_of_a_turn_as_the_application_says(
    tmp_path: Path,
) -> None:
    """The default of 2,000 refuses a runtime that asks for more. A raised limit starts, up to
    that limit and not past it, and with raised bytes reads a turn of more than 2,000 entries."""
    three = reading(3_000)
    bytes_ = three.client_limits.model_copy(update={"max_read_bytes": 2 * 1024 * 1024})
    raised = replace(three, client_limits=bytes_)

    @asynccontextmanager
    async def opened(
        config: AgentBindingConfig, limits: ClientLimits | None
    ) -> AsyncGenerator[AgentRuntime]:
        local = desk(tmp_path, limits=limits)
        await local.open()
        try:
            store = local.agent_store
            assert store is not None
            frames = Frames()
            async with agent_runtime(
                await desk_host(Desk(), frames, ["alex"]),
                frames,
                turn(40, calls=7),
                agent_settings(max_steps=41),
                storage=store.storage,
                config=config,
            ) as runtime:
                yield runtime
        finally:
            await local.aclose()

    await desk(tmp_path).initialize()
    for asked, limits in ((2_001, None), (3_001, raised.client_limits)):
        with pytest.raises(ValueError, match=f"is {asked}, more than"):
            async with opened(reading(asked), limits):
                pass
    async with opened(raised, raised.client_limits) as runtime:
        client = runtime.client(ALEX)
        session = (await client.create(spec=AGENT)).id
        handle = await client.send(session, "hello")
        assert (await handle.result()).stop_reason == "final"
        assert (await client.get(session)).summary.entry_count > 2_000
    highest = reading(10_000)
    async with opened(highest, highest.client_limits):
        pass
