"""SIGTERM ends a deployed host while a page holds its event streams open.

Databricks sends SIGTERM and, 15 seconds later, SIGKILL. Each host is a process of its own on
local PostgreSQL 18, because the signal and the exit are what is tested. The steps wait for what
the host reports, never for a time; `HUNG` only ends a run that would otherwise last for ever."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from base64 import urlsafe_b64encode
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2 as httpx
import pytest
from _databricks_place import Person, Place, cohort, http, place
from _stream import free_port
from test_agent_restart_native import child_path
from test_databricks_embedded import KEY
from test_databricks_realtime import ORIGIN
from test_local_realtime import Reader
from test_local_shutdown import HUNG, said

pytestmark = pytest.mark.integration

CHILD = Path(__file__).with_name("_databricks_process.py")
REALTIME: dict[str, object] = {
    "realtime": {"channels": [{"id": "requests", "payload": "request-event"}]},
    "stores": {
        "schema": "batten_store",
        "components": ["audit", "permissions", "realtime"],
        "sharesApplicationData": True,
        "realtime": {"audiences": {"requests": "everyone"}},
    },
}


@asynccontextmanager
async def host(
    place: Place, mode: str, *arguments: str, **variables: str
) -> AsyncGenerator[tuple[asyncio.subprocess.Process, str]]:
    """One running host and the address of its API."""
    port = free_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(CHILD),
        *(mode, str(place.path), place.server.admin, place.database),
        *(str(place.path / "audit"), str(port), *arguments),
        env={
            "PYTHONPATH": os.pathsep.join([*child_path(), str(CHILD.parent)]),
            "DATABRICKS_APP_PORT": str(port),
            **variables,
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        await said(process, "Uvicorn running on")
        yield process, f"http://127.0.0.1:{port}/api"
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


@asynccontextmanager
async def page(
    http: httpx.AsyncClient, person: Person, url: str
) -> AsyncGenerator[Reader]:
    """One open event stream that has delivered something."""
    async with http.stream("GET", url, headers=person.headers, timeout=HUNG) as events:
        assert events.status_code == 200
        reader = Reader(events)
        await reader.until(b"\n\n")
        yield reader


async def terminate(process: asyncio.subprocess.Process) -> None:
    """uvicorn stops, then raises the signal again: that is how both hosts leave."""
    process.send_signal(signal.SIGTERM)
    await said(process, "Finished server process")
    assert await asyncio.wait_for(process.wait(), HUNG) == -signal.SIGTERM


@pytest.mark.parametrize("mode", ["embedded", "standalone"])
async def test_sigterm_ends_the_agent_stream_and_records_the_turn(
    place: Place, http: httpx.AsyncClient, mode: str
) -> None:
    ana = Person(http, "ana")
    async with host(place, mode) as (process, api):
        session, turn = await ana.start(api)
        await said(process, "turn running")
        follow = f"{api}/agent/events?session_id={session}&since=0"
        async with page(http, ana, follow) as events:
            await terminate(process)
            await events.rest()  # ended, not cut: a cut response raises as it is read
    audit = (place.path / "audit/audit.jsonl").read_text().splitlines()
    frames = [json.loads(line) for line in audit]
    turns = [f["status"] for f in frames if f["operation"].startswith("agent:turn:")]
    assert "stop_reason=cancelled" in turns[-1], turns
    async with place.instance() as another:
        ended = await ana.result(another, session, turn)
        assert ended["stop_reason"] == "cancelled"


@pytest.mark.parametrize("place", [REALTIME], indirect=True)
async def test_sigterm_ends_the_realtime_stream_of_the_command(
    place: Place, http: httpx.AsyncClient
) -> None:
    """The command takes no bindings, so it serves no agents; it does build a broker."""
    directory, bundle, pin = place.release("standalone")
    variables = {
        "BATTEN_ENVIRONMENT_SHA256": pin,
        "BATTEN_POSTGRES_RESOURCE": "postgres:example/app",
        "BATTEN_LEDGER_KEY": urlsafe_b64encode(KEY).decode(),
        "BATTEN_IDENTITY_VERIFICATION": "headers",
        "DATABRICKS_HOST": "https://workspace.example.org",
        "BATTEN_APP_ORIGIN": ORIGIN,
        "BATTEN_AUDIT_DIRECTORY": str(place.path / "audit"),
    }
    given = (str(bundle), str(directory))
    async with (
        host(place, "command", *given, **variables) as (process, api),
        page(http, Person(http, "ana"), f"{api}/realtime/requests") as events,
    ):
        await terminate(process)
        assert b": closed\n\n" in await events.rest()


__all__ = ["cohort", "http", "place"]
