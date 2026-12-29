import asyncio
from datetime import UTC, datetime

from batten.jobs import JobSpec, Store, StoreBackend, Supervisor
from batten.jobs.memory import MemoryStore

NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
SPEC = JobSpec("import", "run-import")


class Executor:
    def __init__(self, code=None):
        self.code, self.gate = code, None

    async def run(self, spec, inputs, record):
        if self.gate is not None:
            await self.gate.wait()
        return self.code


def supervisor(store: Store, executor: Executor, ended) -> Supervisor:
    return Supervisor(store, executor, [SPEC], clock=lambda: NOW, ended=ended)


async def test_ended_is_told_each_final_state_after_the_store_has_it():
    seen = []
    store = MemoryStore()

    async def ended(record, state, code):
        found = await store.get(record.job, record.run_id)
        assert found is not None
        seen.append((record.run_key, state, code, found.state))

    for key, code in (("a", None), ("b", "boom")):
        await StoreBackend(store, lambda: NOW).start(SPEC, key, {}, "ada")
        runner = supervisor(store, Executor(code), ended)
        await runner.tick()
        await runner.drain()
    assert seen == [
        ("a", "succeeded", None, "succeeded"),
        ("b", "failed", "boom", "failed"),
    ]


async def test_abandoning_leaves_the_run_running_for_recovery():
    seen = []
    store = MemoryStore()

    async def ended(record, state, code):
        seen.append(state)

    executor = Executor()
    executor.gate = asyncio.Event()
    record = await StoreBackend(store, lambda: NOW).start(SPEC, "a", {}, "ada")
    runner = supervisor(store, executor, ended)
    await runner.tick()
    await asyncio.sleep(0)
    runner.abandon()
    await asyncio.wait(list(runner._tasks.values()))
    assert seen == []
    found = await store.get("import", record.run_id)
    assert found is not None and found.state == "running"
    assert await runner.recover() == [record.run_id]
    assert runner.job_ids() == {"import"}


async def test_drain_waits_without_cancelling_the_runs():
    store = MemoryStore()
    executor = Executor()
    executor.gate = asyncio.Event()
    record = await StoreBackend(store, lambda: NOW).start(SPEC, "a", {}, "ada")
    runner = supervisor(store, executor, None)
    await runner.tick()
    waiting = asyncio.create_task(runner.drain())
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.sleep(0)
    executor.gate.set()
    await runner.drain()
    found = await store.get("import", record.run_id)
    assert found is not None and found.state == "succeeded"
