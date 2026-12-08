"""Brokers on one PostgreSQL database as instances of one application, shaped like
`MemoryRelayBus` so `tests/realtime/test_relay.py` runs against both."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Any

from batten.postgres import ConnectionSource, SourceSettings, StoreUnavailable
from batten.postgres.realtime import PostgresRealtimeRelay
from pgsupport import SCHEMA
from psycopg import AsyncCursor


class FlakySource(ConnectionSource):
    """A source that can be told to fail, as a database that went away."""

    def __init__(self, conninfo: str, bus: PgRelayBus) -> None:
        super().__init__(SourceSettings(conninfo, SCHEMA, max_size=2))
        self.bus = bus

    async def run(self, work: Callable[[AsyncCursor[Any]], Any], *, retry: bool = True):
        if self.bus.failing:
            raise StoreUnavailable
        return await super().run(work, retry=retry)


class PgRelay(PostgresRealtimeRelay):
    def __init__(self, bus: PgRelayBus, source: FlakySource) -> None:
        super().__init__(source, "test.app", poll_interval_s=0.01, clock=bus.clock)
        self.bus, self.watching, self.closed, self.busy = bus, [], False, 0

    async def watch(self, active: bool) -> None:
        self.busy += 1
        try:
            self.watching.append(active)
            if self.bus.auto:
                await super().watch(active)
                while active and self.cursor is None:
                    await asyncio.sleep(0.005)
            elif active:
                await self.poll_once()  # starts the cursor; reading is left to `poll`
            else:
                await super().watch(False)
        finally:
            self.busy -= 1

    async def aclose(self) -> None:
        self.closed = True
        await super().aclose()


class PgRelayBus:
    def __init__(
        self, conninfo: str, clock: Callable[[], datetime], auto: bool
    ) -> None:
        self.conninfo, self.clock, self.auto = conninfo, clock, auto
        self.failing = False
        self.handles: list[PgRelay] = []
        self._sources: list[FlakySource] = []

    def instance(self) -> PgRelay:
        source = FlakySource(self.conninfo, self)
        self._sources.append(source)
        handle = PgRelay(self, source)
        self.handles.append(handle)
        return handle

    async def poll(self) -> None:
        for handle in self.handles:
            if handle.cursor is not None:
                await handle.poll_once()

    async def settle(self) -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        while any(h.busy for h in self.handles):
            await asyncio.sleep(0.005)

    async def aclose(self) -> None:
        for handle in self.handles:
            await handle.aclose()
        for source in self._sources:
            await source.aclose()
