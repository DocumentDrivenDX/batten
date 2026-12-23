"""An event loop's clock that a test moves by hand, and a provider that stalls on it."""

from __future__ import annotations

import asyncio

from batten.contracts import OperationCall, OperationOutcome


class LoopClock:
    """Deadlines set with `asyncio.timeout` follow this clock, so none needs a real wait."""

    def __init__(self) -> None:
        loop = asyncio.get_running_loop()
        self._real, self._ahead = loop.time, 0.0
        loop.time = self

    def __call__(self) -> float:
        return self._real() + self._ahead

    async def advance(self, seconds: float) -> None:
        """Move on and let every deadline that has now passed end its call."""
        self._ahead += seconds
        for _ in range(5):
            await asyncio.sleep(0)


class Stalled:
    """Answers nothing. It notes how far each step of the clock left it running."""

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
