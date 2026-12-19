"""Followers that replay a session's history over HTTP, and Tether's audit records of their
gates. The host is built and served but never opened, so no PostgreSQL.

Tether queues a record of every gate for the host's audit sink, up to 256 waiting, and drops what
else it is given while the queue is full (`dropped_full`). Batten throws away the records of a
follower's allowed gates, because its own row for each event sent stands for them. Before Tether
0.4.2 each replayed event asked `read_session` up to four times, twice in the follow loop and twice
in the web API's snapshot before the frame, and three followers each replaying the 570 events of
a session of 200 renames filled the queue. From 0.4.2 a replayed event on a session stream asks
once, and batten's sink declines the record of that allowed gate before Tether queues it
(`accepts_audit`), so a replay takes no slot at all."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx2 as httpx
from _stream import serving
from agent_support import Frames
from test_local_realtime import runtime
from test_local_revoked_streams import BASE, agents, rename, started

EVENTS = 200
FOLLOWERS = 3


async def replayed(port: int, cookie: str, session: str) -> str:
    """The stream from the start, read until nothing more comes for half a second."""
    url = f"http://127.0.0.1:{port}{BASE}/agent/events?session_id={session}&since=0"
    seen = ""
    async with (
        httpx.AsyncClient(timeout=None) as client,
        client.stream("GET", url, cookies={"batten_local": cookie}) as response,
    ):
        assert response.status_code == 200
        parts = response.aiter_text()
        while True:
            try:
                seen += await asyncio.wait_for(anext(parts), 0.5)
            except TimeoutError:
                return seen


async def test_followers_replaying_a_session_lose_no_audit_record(
    tmp_path: Path,
) -> None:
    local, frames = runtime(tmp_path), Frames()
    async with agents(local, frames=frames) as (running, storage):
        session = await started(local, running, "alex")
        for n in range(EVENTS):
            await rename(storage, session, "alex", f"t{n}")
        cookie = local.identities.login("alex")
        assert cookie is not None
        async with serving(local.asgi(), local.settings.port, "off"):
            streams = await asyncio.wait_for(
                asyncio.gather(
                    *(
                        replayed(local.settings.port, cookie, session)
                        for _ in range(FOLLOWERS)
                    )
                ),
                30,
            )
        sent = sum(stream.count("event: ") for stream in streams)
        assert all(f"t{EVENTS - 1}" in stream for stream in streams)
        rows = [
            f for f in frames.of("agent:authorization:unknown") if " event=" in f[3]
        ]
        assert len(rows) == sent  # one required row for each event sent, none lost
        # The sink declines each follower's allowed gate before Tether queues it, so the
        # replay takes no queue slot: what is queued is the session's creation, not the events.
        stats = running._host.audit_stats
        assert stats.declined >= sent
        assert stats.enqueued < 20 and stats.dropped_full == 0
    # Leaving `agents` closes the runtime, which raises when Tether lost records.
