"""`LocalRuntime.aclose` runs every step when one fails, or when the drain is cancelled. No PostgreSQL: the host is never
opened and each part only notes that it was closed."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from batten.contracts import ShutdownReport
from batten.hosting.local import LocalRuntime
from test_local_agent_store import desk

STEPS = (
    "drain",
    "jobs",
    "storage one",
    "storage two",
    "agent store",
    "tables",
    "observations",
)
INTERRUPTS = (KeyboardInterrupt, SystemExit, asyncio.CancelledError)
Build = Callable[..., tuple[LocalRuntime, list[str]]]


class Part:
    def __init__(self, name: str, closed: list[str], failing: tuple[str, ...]) -> None:
        self._name, self._closed, self._fails = name, closed, name in failing

    async def aclose(self) -> None:
        self._closed.append(self._name)
        if self._fails:
            raise RuntimeError(f"{self._name} failed")


@pytest.fixture
def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Build:
    def built(*failing: str) -> tuple[LocalRuntime, list[str]]:
        local, closed = desk(tmp_path), []
        parts = {name: Part(name, closed, failing) for name in STEPS}
        local.mount(drain=lambda: parts["drain"].aclose())
        monkeypatch.setattr(local, "jobs", parts["jobs"])
        storage = (parts["storage one"], parts["storage two"])
        monkeypatch.setattr(local, "_storage_providers", lambda: storage)
        monkeypatch.setattr(local, "_agents", parts["agent store"])
        monkeypatch.setattr(local, "tables", parts["tables"])
        monkeypatch.setattr(local, "observations", parts["observations"])
        return local, closed

    return built


@pytest.mark.parametrize("failing", STEPS)
async def test_every_step_runs_after_one_fails(build: Build, failing: str) -> None:
    local, closed = build(failing)
    with pytest.raises(RuntimeError, match=f"^{failing} failed$"):
        await local.aclose()
    assert closed == list(STEPS)


async def test_the_first_error_is_raised_and_names_the_later_ones(build: Build) -> None:
    local, closed = build("jobs", "agent store", "tables")
    with pytest.raises(RuntimeError, match="^jobs failed") as raised:
        await local.aclose()
    assert str(raised.value) == "jobs failed"
    assert raised.value.__notes__ == [
        "Then closing also failed: RuntimeError('agent store failed')",
        "Then closing also failed: RuntimeError('tables failed')",
    ]
    assert closed == list(STEPS)


async def test_a_host_that_still_drains_keeps_its_resources_and_says_so(
    build: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As before: that error is the one raised, and an earlier one is its cause."""
    local, closed = build("jobs")

    async def draining() -> ShutdownReport:
        return ShutdownReport("draining", (), ("cleanup_pending",))

    monkeypatch.setattr(local.host, "aclose", draining)
    with pytest.raises(RuntimeError, match="resources retained") as raised:
        await local.aclose()
    assert str(raised.value.__cause__) == "jobs failed"
    assert closed == ["drain", "jobs"]


async def test_a_close_without_errors_raises_nothing(build: Build) -> None:
    local, closed = build()
    await local.aclose()
    assert closed == list(STEPS)


@pytest.mark.parametrize("hanging", STEPS[1:])
async def test_a_cancel_after_the_drain_ends_the_close_at_once(
    build: Build, monkeypatch: pytest.MonkeyPatch, hanging: str
) -> None:
    """One cancel is enough when every step from this one on hangs, as a timeout sends only one."""
    local, closed = build()
    reached, real = asyncio.Event(), Part.aclose

    async def aclose(self: Part) -> None:
        await real(self)
        if STEPS.index(self._name) >= STEPS.index(hanging):
            reached.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(Part, "aclose", aclose)
    closing = asyncio.create_task(local.aclose())
    await reached.wait()
    closing.cancel()
    done, _ = await asyncio.wait({closing}, timeout=5)
    stopped = closing in done and closing.cancelled()
    while not closing.done():  # leave nothing behind when the assertion below fails
        closing.cancel()
        await asyncio.sleep(0)
    assert stopped
    assert closed == list(STEPS[: STEPS.index(hanging) + 1])


@pytest.mark.parametrize("stop", INTERRUPTS)
async def test_an_interrupt_after_a_failed_step_is_raised_as_itself(
    build: Build, monkeypatch: pytest.MonkeyPatch, stop: type[BaseException]
) -> None:
    local, closed = build("jobs")

    async def interrupted() -> None:
        raise stop

    monkeypatch.setattr(local.tables, "aclose", interrupted)
    with pytest.raises(stop) as raised:
        await local.aclose()
    assert str(raised.value.__cause__) == "jobs failed"
    assert closed == list(STEPS[: STEPS.index("tables")])


@pytest.mark.parametrize("failing", [(), ("jobs",)])
@pytest.mark.parametrize("stop", INTERRUPTS)
async def test_an_interrupt_in_the_drain_is_raised_after_the_rest_is_closed(
    build: Build, stop: type[BaseException], failing: tuple[str, ...]
) -> None:
    local, closed = build(*failing)

    async def interrupted() -> None:
        raise stop

    local.mount(drain=interrupted)
    with pytest.raises(stop) as raised:
        await local.aclose()
    assert closed == list(STEPS)
    notes = [f"Then closing also failed: RuntimeError('{s} failed')" for s in failing]
    assert getattr(raised.value, "__notes__", []) == notes


async def test_a_second_cancel_ends_a_close_that_hangs_after_a_cancelled_drain(
    build: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, closed = build()
    draining, storing = asyncio.Event(), asyncio.Event()

    def hanging(reached: asyncio.Event) -> Callable[[], Awaitable[None]]:
        async def hang() -> None:
            reached.set()
            await asyncio.Event().wait()

        return hang

    local.mount(drain=hanging(draining))
    monkeypatch.setattr(local.tables, "aclose", hanging(storing))
    closing = asyncio.create_task(local.aclose())
    for reached in (draining, storing):
        await asyncio.wait_for(reached.wait(), 5)
        closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, 5)
    assert closed == list(STEPS[: STEPS.index("tables")])
