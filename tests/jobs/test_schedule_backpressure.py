"""A firing refused by `max_concurrency` is offered again, not lost (CONTRACT-020)."""

from datetime import UTC, datetime, timedelta

import pytest
from batten.jobs import JobSpec, ScheduleSpec, Supervisor
from batten.jobs.memory import MemoryStore

START = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
SPEC = JobSpec("import", "run-import", max_concurrency=1)


class Runner:
    async def run(self, spec, inputs, record):
        return None


class World:
    def __init__(self, catch_up):
        self.now = START
        self.store = MemoryStore()
        schedule = ScheduleSpec(
            "often", "run-import", "*/10 * * * *", "UTC", catch_up=catch_up
        )
        self.supervisor = Supervisor(
            self.store, Runner(), [SPEC], [schedule], clock=lambda: self.now
        )

    async def tick(self, **delta):
        self.now += timedelta(**delta)
        await self.supervisor.tick()
        await self.supervisor.drain()
        return [r.run_key for r in await self.store.schedule_runs("often", 10)]

    async def hold(self):
        assert await self.tick() == []
        held, _ = await self.store.insert_run(
            SPEC,
            "held",
            {},
            origin="api",
            schedule=None,
            started_by="ada",
            now=self.now,
        )
        await self.store.claim(1, self.now)
        return held.run_id

    async def release(self, run_id):
        await self.store.finish(run_id, "succeeded", None, self.now)


@pytest.mark.parametrize("catch_up", ["none", "latest"])
async def test_a_refused_firing_runs_once_when_the_slot_frees(catch_up):
    world = World(catch_up)
    held = await world.hold()
    assert await world.tick(minutes=10, seconds=5) == []
    await world.release(held)
    fired = ["schedule:often:20260105T121000Z"]
    assert await world.tick(seconds=15) == fired
    assert await world.tick(seconds=15) == fired


@pytest.mark.parametrize(
    "catch_up,fired", [("none", []), ("latest", ["schedule:often:20260105T122000Z"])]
)
async def test_a_slot_held_past_the_grace_runs_only_the_latest_firing(catch_up, fired):
    world = World(catch_up)
    held = await world.hold()
    assert await world.tick(minutes=10, seconds=5) == []
    assert await world.tick(minutes=10) == []
    await world.release(held)
    assert await world.tick(minutes=2) == fired
