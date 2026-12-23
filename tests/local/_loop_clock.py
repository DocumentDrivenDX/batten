from __future__ import annotations

import asyncio

from batten.contracts import OperationCall, OperationOutcome


class LoopClock:
    def __init__(self) -> None:
        loop = asyncio.get_running_loop()
        self._real, self._ahead = loop.time, 0.0
        loop.time = self

    def __call__(self) -> float:
        return self._real() + self._ahead

    async def advance(self, seconds: float) -> None:
        self._ahead += seconds
        for _ in range(5):
            await asyncio.sleep(0)


class Stalled:
    def __init__(self, *steps: float) -> None:
        self._steps = steps
        self.calls: list[OperationCall] = []
        self.survived: list[float] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        clock = LoopClock()
        for step in self._steps:
            await clock.advance(step)
            self.survived.append(step)
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        return None
