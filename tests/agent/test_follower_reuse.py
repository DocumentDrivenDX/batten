"""CONTRACT-035 rule 6 of the decision: a follower's read gates and a turn's own gates may reuse
an allowed decision for one second. A dispatch and any other read never do. The clock is
fabricated."""

from __future__ import annotations

import asyncio
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Collection,
    Sequence,
)
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.entitlements import EntitlementRow
from batten.tether import AgentRequest, AgentRuntime, HostAuthenticator, mount_api
from batten.tether._follow import Reuse, stream_for, streaming
from batten.tether._session import _within
from entitled import ADA, row
from starlette.routing import Mount, Router
from test_session_entitlements import AGENT, GATE, REFUSAL, A, World, change
from tether.client import Change, ExecutionDenied, ProvidedStorage, SessionPatch
from tether.client.testing import fabricated_storage

ORIGIN = "http://127.0.0.1:1"


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr("batten.tether._follow.monotonic", found)
    return found


class Reading(World):
    """Counts the reads of the entitlement rows."""

    def __init__(self, *script: Any) -> None:
        super().__init__(*script)
        self.reads = 0
        self.read_rows = self.app.read
        self.app.read = self.read

    async def read(
        self, subjects: Collection[str], ids: Collection[str]
    ) -> Sequence[EntitlementRow]:
        self.reads += 1
        return await self.read_rows(subjects, ids)

    @asynccontextmanager
    async def stored(self) -> AsyncGenerator[tuple[AgentRuntime, ProvidedStorage]]:
        async with fabricated_storage() as storage, self.open(storage) as runtime:
            yield runtime, storage


async def event(storage: ProvidedStorage, session: str, title: str) -> None:
    """A change in the session that asks no gate of its own."""
    await storage.store.update(session, "ada", SessionPatch(title=title))


async def until(stream: AsyncIterator[Change], title: str) -> None:
    """Read the stream through the change that gives the session this title."""
    async with asyncio.timeout(5):
        async for item in stream:
            entries = getattr(item, "entries", ())
            if any(e.facts.get("value") == title for e in entries):
                return


async def test_a_stream_decides_once_a_second_and_a_revoked_row_ends_it(
    clock: Clock,
) -> None:
    world = Reading()
    async with world.stored() as (runtime, storage):
        session = await runtime.start_session(ADA, AGENT, A)
        client = runtime.client(ADA)
        world.reads = 0
        stream = client.follow(session_id=session, since=0)
        for number in range(3):
            await event(storage, session, f"t{number}")
            await until(stream, f"t{number}")
        assert world.reads == 1

        world.revoke()
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await client.get(session)  # any other read sees it at once
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await client.send(session, "hello")
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await anext(client.follow(session_id=session, since=0))  # and a new stream

        clock.now += 0.99
        await event(storage, session, "t3")
        await until(stream, "t3")
        clock.now += 0.01
        await event(storage, session, "t4")
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await until(stream, "t4")


async def test_reuse_is_for_one_session_and_is_renewed_only_by_a_decision(
    clock: Clock,
) -> None:
    world = Reading()
    async with world.stored() as (runtime, storage):
        first = await runtime.start_session(ADA, AGENT, A)
        second = await runtime.start_session(ADA, AGENT, A)
        world.reads = 0
        stream = runtime.client(ADA).follow(since=0)
        for number, (session, reads) in enumerate([
            (first, 1),
            (second, 2),
            (first, 2),
        ]):
            await event(storage, session, f"t{number}")
            if number == 0:
                # The stream starts with both sessions' creation, which it decides too.
                await until(stream, "t0")
                reads = world.reads
                assert reads == 2
                continue
            await until(stream, f"t{number}")
            assert world.reads == reads
        clock.now += 0.6
        await event(storage, first, "t3")
        await until(stream, "t3")
        assert world.reads == 2
        clock.now += 0.6  # 1.2 s after the decision, though it was reused since
        await event(storage, first, "t4")
        await until(stream, "t4")
        assert world.reads == 3


async def test_a_refused_or_failed_answer_is_never_reused(clock: Clock) -> None:
    world = Reading()
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        client = runtime.client(ADA)
        for stop in (world.revoke, world.fail):
            with streaming():
                stop()
                with pytest.raises(ExecutionDenied):
                    await client.get(session)
                world.restore()
                await client.get(session)
                with streaming():  # a stream of its own: nothing carried over
                    stop()
                    with pytest.raises(ExecutionDenied):
                        await client.get(session)


@asynccontextmanager
async def followed_turn(world: Reading) -> AsyncGenerator[tuple[Any, list[str]]]:
    """A turn with a follower that has just been allowed, and whose clock never moves."""
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        client, seen = runtime.client(ADA), list[str]()

        async def watch() -> None:
            async for item in client.follow(session_id=session, since=0):
                seen.append(type(item).__name__)

        watcher = asyncio.create_task(watch())
        while not seen:
            await asyncio.sleep(0.01)
        try:
            yield await client.send(session, "hello"), seen
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)


async def test_dispatch_sees_a_revoked_row_at_once_beside_a_follower(
    clock: Clock,
) -> None:
    world = Reading(change("one"))
    world.before_dispatch = world.revoke
    world.frames.on_refusal = world.restore
    async with followed_turn(world) as (turn, _):
        assert (await turn.result()).stop_reason == "final"
    assert world.refusals(REFUSAL) == ["not_entitled tool=change"]
    assert world.changed == []


async def test_a_turn_asks_once_a_second_for_each_held_resource(clock: Clock) -> None:
    held = {"item": ("one", "sibling")}
    counts: list[tuple[int, list[object]]] = []
    for script in ([], [change("one"), change("one"), change("one")]):
        world = Reading(*script)
        async with world.stored() as (runtime, _):
            session = await runtime.start_session(ADA, AGENT, held)
            world.hook.clear()
            world.app.resolved.clear()
            turn = await runtime.client(ADA).send(session, "hello")
            while len(world.model.requests) <= len(script):
                await asyncio.sleep(0)  # ask no gate from outside the turn
            gates = [r for r in world.hook if r.action != "dispatch"]
            counts.append((len(gates), [id for _, id in world.app.resolved]))
            assert (await turn.result()).stop_reason == "final"
    (few, quiet), (many, busy) = counts
    assert few > 2 and many > few + 6
    assert quiet == ["one", "sibling"]  # one call for each, however many gates asked
    # Each dispatch asks for both again, then for its record, and so does `Host.invoke`.
    assert busy == ["one", "sibling", *["one", "sibling", "one", "one"] * 3]


@pytest.mark.parametrize(("later", "steps"), [(0.99, 2), (1.0, 1)])
async def test_a_turn_is_refused_at_its_first_gate_a_second_after_a_revocation(
    clock: Clock, later: float, steps: int
) -> None:
    """The clock moves only here, so the row goes as long after the turn's answer as it can."""
    world = Reading(change("one"))

    def revoke(request: AgentRequest) -> bool:
        if request.action == "dispatch":
            world.revoke()
            clock.now += later
        return True

    world.on_hook = revoke
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        await runtime.client(ADA).send(session, "hello")
        async with asyncio.timeout(5):  # nothing but the turn asks a gate meanwhile
            while len(world.model.requests) < 2 and not world.refusals(GATE):
                await asyncio.sleep(0)
        assert len(world.model.requests) == steps
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await runtime.client(ADA).send(session, "again")  # a new turn starts empty
    assert world.refusals(GATE)[0].startswith("not_entitled gate=")


async def test_a_turn_does_not_reuse_what_a_follower_beside_it_was_allowed(
    clock: Clock,
) -> None:
    """The turn asked at 100 s and the follower at 100.5 s. The row is gone at 101 s."""
    world = Reading(change("one"))
    dispatched, go_on = asyncio.Event(), asyncio.Event()

    async def pause(request: AgentRequest) -> bool:
        if request.action == "dispatch":
            dispatched.set()
            await go_on.wait()
        return True

    world.authorize = pause
    async with world.stored() as (runtime, _), asyncio.timeout(5):
        session = await runtime.start_session(ADA, AGENT, A)
        client = runtime.client(ADA)
        await client.send(session, "hello")
        await dispatched.wait()
        clock.now += 0.5
        stream = client.follow(session_id=session, since=0)
        await anext(stream)
        world.revoke()
        clock.now += 0.5
        go_on.set()
        while not world.refusals(GATE):  # nothing but the turn asks a gate meanwhile
            await asyncio.sleep(0)
        assert len(world.model.requests) == 1
        await anext(stream)  # the follower's own answer is half a second old


async def test_an_answer_is_as_old_as_its_question(clock: Clock) -> None:
    """Reading the rows takes half a second, and that half counts."""

    class Slow(Reading):
        async def read(
            self, subjects: Collection[str], ids: Collection[str]
        ) -> Sequence[EntitlementRow]:
            found = await super().read(subjects, ids)
            clock.now += 0.5
            return found

    world = Slow()
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        client, counts = runtime.client(ADA), list[int]()
        world.reads = 0
        with _within(session, Reuse()):
            for later in (0, 0.25, 0.25):  # 0, 0.75 and 1 s after the question
                clock.now += later
                await client.get(session)
                counts.append(world.reads)
    assert counts == [1, 1, 2]


async def test_a_turn_asks_again_after_a_refusal_and_for_any_other_session(
    clock: Clock,
) -> None:
    world = Reading()
    async with world.stored() as (runtime, _):
        first = await runtime.start_session(ADA, AGENT, A)
        second = await runtime.start_session(ADA, AGENT, A)
        client = runtime.client(ADA)

        async def reads(session: str) -> int:
            before = world.reads
            await client.get(session)
            return world.reads - before

        for stop in (world.revoke, world.fail):
            with _within(first, Reuse()):
                stop()
                for _ in range(2):
                    with pytest.raises(ExecutionDenied):
                        await client.get(first)
                world.restore()
                assert await reads(first) == 1  # the refusals were not kept
                assert await reads(first) == 0
                assert await reads(second) > 0
                assert await reads(second) > 0


async def test_every_dispatch_asks_about_the_record_it_names(clock: Clock) -> None:
    world = Reading(change("one"), change("one"))

    def exclude(request: AgentRequest) -> bool:
        if request.action == "dispatch":
            world.app.rows.append(row("ada", "item", "one", "deny", action="change"))
        return True

    world.on_hook = exclude
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        turn = await runtime.client(ADA).send(session, "hello")
        assert (await turn.result()).stop_reason == "final"
    # The first call is refused by the host's own check, the second already at dispatch.
    assert world.refusals(REFUSAL) == ["excluded tool=change"]
    assert [id for _, id in world.app.resolved] == ["one"] * 3
    assert world.changed == []


class Wire:
    """One GET on the mounted API, as raw ASGI in the test's own loop."""

    def __init__(self, api: Router, path: str, query: str = "") -> None:
        self.api, self.status, self.chunks = api, 0, bytearray()
        self.asked = False
        self.scope: dict[str, Any] = {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "http_version": "1.1",
            "path": f"/api/agent/{path}",
            "raw_path": b"",
            "root_path": "",
            "query_string": query.encode(),
            "headers": [(b"host", b"127.0.0.1:1")],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 1),
        }

    async def receive(self) -> dict[str, Any]:
        if self.asked:
            await asyncio.Event().wait()
        self.asked = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(self, message: Any) -> None:
        self.status = message.get("status", self.status)
        self.chunks.extend(message.get("body", b""))

    async def run(self) -> None:
        await self.api(self.scope, self.receive, self.send)

    async def shows(self, text: str) -> None:
        async with asyncio.timeout(5):
            while text.encode() not in self.chunks:
                await asyncio.sleep(0.01)


async def test_the_event_route_reuses_for_its_own_stream_only(clock: Clock) -> None:
    """Over HTTP, Tether also reads the session again for every event it sends."""
    world = Reading()
    async with world.stored() as (runtime, storage):
        session = await runtime.start_session(ADA, AGENT, A)
        api = Router([
            mount_api(runtime, HostAuthenticator(lambda _: ADA), origin=ORIGIN)
        ])
        world.reads = 0
        events = Wire(api, "events", f"session_id={session}&since=0")
        stream = asyncio.create_task(events.run())
        try:
            for number in range(3):
                await event(storage, session, f"title-{number}")
                await events.shows(f"title-{number}")
            assert world.reads == 1

            world.revoke()
            other = Wire(api, f"sessions/{session}")
            await other.run()
            assert other.status == 403
            clock.now += 1
            await event(storage, session, "title-3")
            async with asyncio.timeout(5):
                await stream
            assert b"title-3" not in events.chunks
        finally:
            stream.cancel()
            await asyncio.gather(stream, return_exceptions=True)


@pytest.mark.parametrize(
    ("path", "reuses"),
    [
        ("events", True),
        ("sessions/by-ref/x/agent/events", False),
        ("sessions/events", False),
        ("events/", False),
    ],
)
@pytest.mark.parametrize("above", ["", "/apps/desk"])
async def test_only_the_event_route_is_a_stream(
    monkeypatch: pytest.MonkeyPatch, path: str, reuses: bool, above: str
) -> None:
    found: list[bool] = []
    gate = cast(Any, SimpleNamespace(action="read_session"))

    async def tether(*_: Any) -> None:
        found.append(stream_for(gate) is not None)

    monkeypatch.setattr("batten.tether._api.create_api", lambda **_: tether)
    runtime = cast(AgentRuntime, SimpleNamespace(clients=None))
    api = mount_api(runtime, HostAuthenticator(lambda _: ADA), origin=ORIGIN)
    wire = Wire(Router([Mount(above, routes=[api])]), path)
    wire.scope["path"] = above + wire.scope["path"]
    await wire.run()
    assert found == [reuses]
