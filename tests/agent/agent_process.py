"""Child process for the restart test: approve a `decide`, then hang inside it until killed.

Arguments: conninfo, schema, desk file, session file, sentinel file."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from agent_support import (
    FileDesk,
    Frames,
    agent_runtime,
    agent_settings,
    desk_host,
    postgres_storage,
)
from batten.contracts import Actor, OperationCall, OperationOutcome
from pydantic import JsonValue
from tether.client import Answer, ModelResponse, ToolCall
from tether.models.testing import ScriptedModel


class HangingDesk(FileDesk):
    def __init__(self, path: Path, sentinel: Path) -> None:
        super().__init__(path)
        self.sentinel = sentinel

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        outcome = await super().invoke(call)
        if call.operation == "decide":
            self.sentinel.write_text("applied")
            await asyncio.Event().wait()
        return outcome


async def main(
    conninfo: str, schema: str, desk_file: str, session_file: str, sentinel: str
) -> None:
    desk = HangingDesk(Path(desk_file), Path(sentinel))
    row = next(iter(desk.rows.values()))
    arguments: dict[str, JsonValue] = {
        "id": row["id"],
        "revision": row["revision"],
        "decision": "approved",
    }
    frames = Frames()
    host = await desk_host(desk, frames, ["alex", "sam"])
    model = ScriptedModel([
        ModelResponse(
            tool_calls=(ToolCall(id="c1", name="decide", arguments=arguments),),
            finish_reason="tool_calls",
        )
    ])
    async with postgres_storage(conninfo, schema, migrate=False) as resources:
        settings = agent_settings(approval="manual")
        async with agent_runtime(
            host, frames, model, settings, storage=resources.storage
        ) as runtime:
            client = runtime.client(Actor("alex", "cookie-a"))
            session = await client.create(spec="desk-assistant")
            Path(session_file).write_text(session.id)
            waiting = await (await client.send(session.id, "Approve it")).result()
            handle = await client.confirm(
                session.id, waiting.pending[0].invocation_id, Answer(approved=True)
            )
            assert handle is not None
            await handle.result()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:6]))
