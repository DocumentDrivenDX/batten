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
        assert len(rows) == sent
        stats = running._host.audit_stats
        assert stats.declined >= sent
        assert stats.enqueued < 20 and stats.dropped_full == 0
