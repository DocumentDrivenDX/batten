from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, cast

from batten.capabilities import Context, Proceed
from batten.contracts import OperationCall, OperationOutcome

from ._table import Table, refusal
from ._wire import (
    HookFailure,
    Limits,
    Message,
    Oversize,
    outcome_in,
    outcome_out,
    shape,
    start,
)


class Wire(Protocol):
    async def send(self, message: Mapping[str, object]) -> None: ...

    async def receive(self) -> Message: ...


class Progress:
    def __init__(self) -> None:
        self.stage = "before"
        self.invocation: str | None = None

    def failed(self, call: OperationCall) -> OperationOutcome:
        if self.stage == "before":
            return OperationOutcome("unavailable", call.key or "", {}, "hook_failed")
        invocation = self.invocation or call.key or ""
        return OperationOutcome("uncertain", invocation, {}, "hook_failed")

    async def proceed(
        self, proceed: Proceed, inputs: Mapping[str, object] | None
    ) -> OperationOutcome:
        if self.stage != "before":
            raise HookFailure("second_proceed")
        self.stage = "running"
        outcome = await (proceed() if inputs is None else proceed(inputs))
        self.stage, self.invocation = "after", outcome.invocation
        return outcome


async def converse(
    process: Wire,
    call: OperationCall,
    context: Context,
    proceed: Proceed,
    progress: Progress,
    limits: Limits,
) -> OperationOutcome:
    table = Table(context, limits)
    await process.send(start(call))
    while True:
        message = await process.receive()
        kind = message["type"]
        if kind == "capability":
            ident, reply = await table.handle(message)
            try:
                await process.send(reply)
            except Oversize:
                await process.send(refusal(ident, "response_too_large"))
        elif kind == "proceed":
            outcome = await progress.proceed(proceed, _inputs(message))
            await process.send({"type": "proceeded", "outcome": outcome_out(outcome)})
        elif kind == "done":
            shape(message, frozenset({"outcome"}))
            fallback = progress.invocation or call.key or ""
            return outcome_in(message["outcome"], fallback)
        else:
            raise HookFailure("malformed")


def _inputs(message: dict[str, object]) -> Mapping[str, object] | None:
    if "inputs" not in message:
        shape(message, frozenset())
        return None
    shape(message, frozenset({"inputs"}))
    if not isinstance(message["inputs"], dict):
        raise HookFailure("malformed")
    return cast("dict[str, object]", message["inputs"])
