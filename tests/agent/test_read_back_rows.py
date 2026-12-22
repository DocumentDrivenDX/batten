"""The audit row of one load of a session's stored messages (CONTRACT-033 audit)."""

from __future__ import annotations

import re

from agent_support import Desk, Frames, agent_runtime, agent_settings, desk_host
from test_session_scope import ALEX, final
from tether.models.testing import ScriptedModel


async def test_the_row_of_a_read_back_says_how_many_messages_it_covers() -> None:
    desk, frames = Desk(), Frames()
    model = ScriptedModel([final("One."), final("Two.")])
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await (await client.send(session.id, "hello")).result()
        first = len(frames.items)
        await (await client.send(session.id, "again")).result()
    covered = [
        re.search(
            r" message_count=(\d+) first_position=(\d+) last_position=(\d+)", f[3]
        )
        for f in frames.items[first:]
        if f[3].startswith("authorization action=read_session allowed=true")
    ]
    rows = [tuple(map(int, found.groups())) for found in covered if found]
    # A model step loads all three stored messages; the result, this turn's own two.
    assert {count for count, _, _ in rows} == {3, 2}
    assert all(start < end for _, start, end in rows)
