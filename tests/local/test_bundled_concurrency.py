"""A bundled app's host serves calls that overlap, as the plain local host does."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from batten.contracts import (
    Actor,
    ArtifactRef,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local._app_cli import BUNDLED_CONCURRENCY, bundled_host

ARTIFACT = ArtifactRef("app-1", "digest-1")
ALEX = Actor("alex", "session-1")
OPERATIONS = (Operation("snapshot", False), Operation("note", True))


class Identity:
    async def check(self, actor: Actor, operation: str) -> bool:
        return True


class Observations:
    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        return None


class Worker:
    """Holds each call until every expected call has arrived."""

    def __init__(self, expected: int) -> None:
        self.expected = expected
        self.arrived = 0
        self.all_here = asyncio.Event()

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.arrived += 1
        if self.arrived == self.expected:
            self.all_here.set()
        await asyncio.wait_for(self.all_here.wait(), 1.0)
        return OperationOutcome("succeeded", call.key or "", {})

    async def aclose(self) -> None:
        return None


async def test_overlapping_calls_reach_the_worker_together() -> None:
    worker = Worker(BUNDLED_CONCURRENCY)
    host = bundled_host(ARTIFACT, OPERATIONS, Identity(), Observations(), worker)
    async with host:
        assert await host.admit(ARTIFACT)
        reads = [OperationCall("snapshot", {}, ALEX) for _ in range(2)]
        writes = [
            OperationCall("note", {}, ALEX, f"{n:032x}")
            for n in range(BUNDLED_CONCURRENCY - 2)
        ]
        outcomes = await asyncio.gather(*(host.invoke(c) for c in reads + writes))
    assert BUNDLED_CONCURRENCY > 1
    assert [o.status for o in outcomes] == ["succeeded"] * BUNDLED_CONCURRENCY
