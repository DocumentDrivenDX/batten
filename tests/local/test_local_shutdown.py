"""Ctrl-C ends the local host while a page holds its event streams open.

The host is a process of its own, because the signal and the exit status are what is tested.
Each step waits for what the host reports, never for a time; `HUNG` only ends a run that would
otherwise last for ever."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx2 as httpx
import pytest
from _stream import free_port
from agent_support import Desk as FakeDesk
from agent_support import (
    Frames,
    agent_runtime,
    agent_settings,
    desk_host,
    postgres_storage,
)
from batten.contracts import Actor
from batten.tether import provision_agent_store
from pgsupport import LOGIN, PROVISIONER, PgServer, q
from test_agent_restart_native import child_path
from test_local_realtime import Reader
from tether.client import ModelResponse
from tether.models.testing import ScriptedModel

pytestmark = pytest.mark.integration

CHILD = Path(__file__).with_name("_shutdown_process.py")
SCHEMA = "batten_agent"
BLAKE = Actor("blake", "cookie-b")
HUNG = 60


@dataclass
class Desk:
    """The running host, and Blake's browser with a turn that has not ended."""

    process: asyncio.subprocess.Process
    http: httpx.AsyncClient
    session: str
    turn: str
    audit: Path

    @asynccontextmanager
    async def page(self, path: str) -> AsyncGenerator[Reader]:
        """One open event stream that has delivered something."""
        async with self.http.stream("GET", path) as response:
            assert response.status_code == 200
            reader = Reader(response)
            await reader.until(b"\n\n")
            yield reader

    def follow(self) -> str:
        return f"agent/events?session_id={self.session}&since=0"

    async def interrupt(self) -> None:
        """Ctrl-C, then a normal exit after the caller's own cleanup."""
        self.process.send_signal(signal.SIGINT)
        await said(self.process, "closed")
        assert await asyncio.wait_for(self.process.wait(), HUNG) == 0


async def said(process: asyncio.subprocess.Process, marker: str) -> None:
    assert process.stdout is not None
    seen = ""
    async with asyncio.timeout(HUNG):
        async for line in process.stdout:
            seen += line.decode()
            if marker in line.decode():
                return
    raise AssertionError(f"the host ended before it said {marker!r}: {seen}")


@pytest.fixture
async def store(pg_server: PgServer) -> str:
    """The runtime role's connection to a provisioned agent store."""
    database = "agent_" + os.urandom(4).hex()
    pg_server.execute(q(f"CREATE DATABASE {database}"))
    pg_server.execute(q(f"GRANT CREATE ON DATABASE {database} TO {PROVISIONER}"))
    await provision_agent_store(
        pg_server.conninfo(PROVISIONER, database), runtime_role=LOGIN, schema=SCHEMA
    )
    return pg_server.conninfo(LOGIN, database)


@asynccontextmanager
async def desk(
    path: Path, store: str, mode: str, stopping: float = 0, *lose: str
) -> AsyncGenerator[Desk]:
    assets = path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<h1>app</h1>")
    (assets / "thumbnail.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    port = free_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(CHILD),
        *(str(path / "data"), str(port), str(assets), store, SCHEMA, mode),
        str(stopping),
        *lose,
        env={"PYTHONPATH": os.pathsep.join(child_path())},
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
            (
                await http.post("local-session", json={"actor": "blake"})
            ).raise_for_status()
            made = {"request_id": "c1", "spec": "desk-assistant"}
            created = await http.post("agent/sessions", json=made)
            session = created.raise_for_status().json()["id"]
            turn = {"request_id": "t1", "text": "What waits?"}
            url = f"agent/sessions/{session}/turns"
            sent = (await http.post(url, json=turn)).raise_for_status().json()
            await said(process, "turn running")
            yield Desk(
                process, http, session, sent["turn_id"], path / "data/audit.jsonl"
            )
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


async def cancelled_and_usable(store: str, stopped_desk: Desk) -> None:
    """The stopped turn is recorded as cancelled, in the host's audit record and in the store,
    and the session goes on elsewhere."""
    session, turn = stopped_desk.session, stopped_desk.turn
    audit = [json.loads(line) for line in stopped_desk.audit.read_text().splitlines()]
    turns = [f["status"] for f in audit if f["operation"].startswith("agent:turn:")]
    assert "stop_reason=cancelled" in turns[-1], turns
    frames = Frames()
    host = await desk_host(FakeDesk(), frames, ["blake"])
    model = ScriptedModel([ModelResponse(content="Again.", finish_reason="stop")])
    async with (
        postgres_storage(store, SCHEMA) as resources,
        agent_runtime(
            host, frames, model, agent_settings(), storage=resources.storage
        ) as runtime,
    ):
        client = runtime.client(BLAKE)
        stopped = await client.turn_result(session, turn)
        assert stopped is not None and stopped.stop_reason == "cancelled"
        again = await (await client.send(session, "Again")).result()
        assert again.stop_reason == "final"


async def test_ctrl_c_ends_the_streams_and_the_turn(tmp_path: Path, store: str) -> None:
    async with (
        desk(tmp_path, store, "drained") as running,
        running.page(running.follow()) as agent,
        running.page("realtime/requests") as channel,
    ):
        await running.interrupt()
        # Each stream was ended, not cut: a cut response raises as it is read.
        await agent.rest()
        assert b": closed\n\n" in await channel.rest()
    await cancelled_and_usable(store, running)


async def test_ctrl_c_waits_for_a_turn_that_is_slow_to_stop(
    tmp_path: Path, store: str
) -> None:
    """The turn outlasts Tether's own shutdown limit, 0.1 s here. No page is open, because the
    host would wait for its stream, and so for the turn."""
    async with desk(tmp_path, store, "drained", stopping=3) as running:
        await running.interrupt()
    await cancelled_and_usable(store, running)


async def test_ctrl_c_ends_the_host_under_streams_it_does_not_own(
    tmp_path: Path, store: str
) -> None:
    """A stream that nothing ends is cut at the host's limit. So is the agent API's when the
    caller did not hand over its close; the caller's own cleanup still ends the turn."""
    async with (
        desk(tmp_path, store, "undrained") as running,
        running.page(running.follow()),
        running.page("unowned"),
    ):
        await running.interrupt()
    await cancelled_and_usable(store, running)


@pytest.mark.parametrize("mode", ["drained", "undrained"])
async def test_a_lost_audit_record_fails_the_exit_after_everything_is_closed(
    tmp_path: Path, store: str, mode: str
) -> None:
    """`drained` raises as the server stops, `undrained` in the caller's own cleanup."""
    async with desk(tmp_path, store, mode, 0, "lose") as running:
        running.process.send_signal(signal.SIGINT)
        await said(running.process, "local closed")
        assert await asyncio.wait_for(running.process.wait(), HUNG) == 1
