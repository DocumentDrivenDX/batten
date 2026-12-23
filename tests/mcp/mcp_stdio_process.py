"""An MCP stdio server process over a real Host with fabricated notes, for one person.

The test starts it as a child through the official MCP client. Each frame the host writes goes
to stderr as JSON, so the test can read the surface it names."""

from __future__ import annotations

import asyncio
import json
import sys

from batten.contracts import Actor
from batten.mcp import serve_stdio
from mcp_support import Frames, Notes, People, notes_host, notes_server


class Printed(Frames):
    async def capture(self, actor, operation, invocation, status, mutation) -> None:
        await super().capture(actor, operation, invocation, status, mutation)
        frame = self.items[-1]
        print(json.dumps(frame.__dict__), file=sys.stderr, flush=True)


async def main(subject: str) -> None:
    notes = Notes()
    notes.add(subject, "Fabricated note")
    host = await notes_host(notes, Printed(), [subject])
    try:
        await serve_stdio(
            notes_server(People([subject]).check),
            Actor(subject, "local"),
            host.invoke_scoped,
        )
    finally:
        await host.aclose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
