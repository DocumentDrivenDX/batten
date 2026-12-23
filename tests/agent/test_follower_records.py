"""CONTRACT-033 audit of followers: one row as a stream opens and one for each event it
delivers. The gates are all asked, and only a refused one has a row of its own."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

import pytest
from agent_support import Frames, agent_runtime, agent_settings
from batten.contracts import Actor, audit_facts
from batten.tether import AgentCall, AgentRuntime, HostAuthenticator, mount_api
from desk_evals import FabricatedDesk
from entitled import ADA, OPERATIONS
from starlette.routing import Router
from test_follower_reuse import ORIGIN, Wire
from test_session_entitlements import AGENT, GATE, TOOLS, A, World, change
from tether.client import (
    ExecutionDenied,
    ModelPort,
    ModelRequest,
    ModelResponse,
    ReplyReset,
    ReplyText,
    TextDelta,
)
from tether.models.testing.scripted import observe_fixture, prepare_fixture
from tether_web_api import ApiSettings

CHECK = "agent:authorization:unknown"
ALLOWED = "authorization action=read_session allowed=true reason=allowed"
OPENED = f"{ALLOWED} stream=opened"
WORDS = 5
FOLLOWERS = pytest.mark.parametrize("http", [True, False], ids=["http", "in-process"])


class Talking(FabricatedDesk):
    """One tool call, then an answer in `WORDS` pieces."""

    async def _stream(
        self, request: ModelRequest
    ) -> AsyncIterator[TextDelta | ModelResponse]:
        if request.messages[-1].role == "user":
            yield change("one")
            return
        text = ["word "] * WORDS
        response = ModelResponse(content="".join(text), finish_reason="stop")
        identity = await prepare_fixture(request)
        for piece in text:
            yield TextDelta(text=piece, identity=identity)
            await asyncio.sleep(0.02)
        await observe_fixture(request, identity, response, self.provider)
        yield response


class Log(Frames):
    """Keeps each row's attributes, and fails to write the rows `fails` names."""

    def __init__(self) -> None:
        super().__init__()
        self.fails: Callable[[str], bool] = lambda _: False
        self.slots: list[tuple[str, Mapping[str, object]]] = []

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if self.fails(status):
            raise OSError("fabricated full disk")
        await super().capture(actor, operation, invocation, status, mutation)
        facts = audit_facts()
        self.slots.append((status, facts.attributes if facts else {}))

    def checks(self) -> list[str]:
        return [f[3] for f in self.of(CHECK)]

    def events(self) -> list[str]:
        return [s.split("event=")[1] for s in self.checks() if " event=" in s]


class Follower:
    """One follower, over HTTP or in process. Without `session`, of all the person's."""

    def __init__(self, runtime: AgentRuntime, session: str | None, http: bool) -> None:
        self.names: list[str] = []
        self.texts: list[str] = []
        self.reasons: list[str] = []
        self.error: Exception | None = None
        self.wire: Wire | None = None
        if http:
            auth = HostAuthenticator(lambda _: ADA)
            api = Router([mount_api(runtime, auth, origin=ORIGIN)])
            one = f"session_id={session}&" if session else ""
            self.wire = Wire(api, "events", f"{one}since=0")
        self.task = asyncio.create_task(self._run(runtime, session))

    async def _run(self, runtime: AgentRuntime, session: str | None) -> None:
        if self.wire is not None:
            await self.wire.run()
            return
        try:
            async for item in runtime.client(ADA).follow(session_id=session, since=0):
                name = re.sub(r"(?<!^)(?=[A-Z])", "_", type(item).__name__)
                self.names.append(name.lower())
                if isinstance(item, ReplyText):
                    self.texts.append(item.text)
                if isinstance(item, ReplyReset):
                    self.reasons.append(item.reason)
        except ExecutionDenied as error:
            self.error = error

    @property
    def delivered(self) -> list[str]:
        if self.wire is None:
            return self.names
        found = re.findall(rb"^event: (\w+)$", bytes(self.wire.chunks), re.MULTILINE)
        return [name.decode() for name in found]

    @property
    def said(self) -> str:
        """The text of the reply that was delivered."""
        if self.wire is None:
            return "".join(self.texts)
        return "".join(data["text"] for data in self._sent("reply_text"))

    @property
    def resets(self) -> list[str]:
        """Why a reply that was begun was taken back."""
        if self.wire is None:
            return self.reasons
        return [data["reason"] for data in self._sent("reply_reset")]

    def _sent(self, name: str) -> list[Any]:
        assert self.wire is not None
        event = rf"^event: {name}\r?\ndata: (.*)$".encode()
        found = re.findall(event, bytes(self.wire.chunks), re.MULTILINE)
        return [json.loads(data) for data in found]

    @property
    def failed(self) -> bool:
        """Whether the client can tell that the stream broke off."""
        if self.wire is None:
            return self.error is not None and self.error.args == ("audit_unavailable",)
        return self.delivered[-1:] == ["stream_failed"]


class Spoken(World):
    def __init__(self, attributes: Any = None) -> None:
        super().__init__()
        self.log, self.attributes = Log(), attributes
        self.talking: ModelPort = Talking()

    @asynccontextmanager
    async def started(self) -> AsyncGenerator[tuple[AgentRuntime, str]]:
        async with (
            self.app.host() as host,
            agent_runtime(
                host,
                self.log,
                self.talking,
                agent_settings(tools=TOOLS),
                operations=OPERATIONS,
                facts={},
                guard=self.guard,
                authorize=self.authorize,
                attributes=self.attributes,
                config=self.config,
            ) as runtime,
        ):
            yield runtime, await runtime.start_session(ADA, AGENT, A)


async def turn(runtime: AgentRuntime, session: str) -> None:
    result = await (await runtime.client(ADA).send(session, "hello")).result()
    assert result.stop_reason == "final"


async def settled(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not done():
            await asyncio.sleep(0.01)


async def closed(follower: Follower) -> None:
    follower.task.cancel()
    await asyncio.gather(follower.task, return_exceptions=True)


async def alone() -> list[str]:
    """The checks of the same turn with nobody following."""
    world = Spoken()
    async with world.started() as (runtime, session):
        await turn(runtime, session)
    return world.log.checks()


@FOLLOWERS
async def test_every_delivered_event_has_one_row_and_allowed_checks_have_none(
    http: bool,
) -> None:
    world = Spoken()
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, http)
        await settled(lambda: bool(follower.delivered))
        await turn(runtime, session)
        await settled(lambda: "reply_text" in follower.delivered)
        await asyncio.sleep(0.2)
        await closed(follower)
    assert world.changed == ["one"]
    assert {"session_updated", "entries_appended"} < set(follower.delivered)
    assert world.log.events() == follower.delivered
    checks = world.log.checks()
    assert checks.count(OPENED) == 1
    # Beside them are the checks outside the stream, as without a follower. Over HTTP these
    # include the two of the request that asks for the stream.
    others = [s for s in checks if " event=" not in s and s != OPENED]
    assert others == [ALLOWED] * (len(await alone()) + 2 * http)
    assert {f[2] for f in world.log.of(CHECK) if "event=" in f[3]} == {session}


@FOLLOWERS
async def test_a_follower_of_all_sessions_has_rows_that_name_each_session(
    http: bool,
) -> None:
    world = Spoken()
    async with world.started() as (runtime, session):
        follower = Follower(runtime, None, http)
        await settled(lambda: bool(follower.delivered))
        other = await runtime.start_session(ADA, AGENT, A)
        await settled(lambda: len(follower.delivered) > 1)
        await asyncio.sleep(0.1)
        await closed(follower)
    rows = world.log.of(CHECK)
    assert [f[2] for f in rows if f[3] == OPENED] == ["owner:ada"]
    assert world.log.events() == follower.delivered
    assert [f[2] for f in rows if " event=" in f[3]] == [session, other]


@FOLLOWERS
async def test_a_refusal_in_the_stream_is_recorded_and_ends_it(http: bool) -> None:
    world = Spoken()
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, http)
        await settled(lambda: bool(follower.delivered))
        seen = len(follower.delivered)
        async with asyncio.timeout(5):
            sending = asyncio.create_task(turn(runtime, session))
            await settled(lambda: len(follower.delivered) > seen)
            world.on_hook = lambda _: False
            await follower.task
            await asyncio.gather(sending, return_exceptions=True)
    assert world.log.events() == follower.delivered
    assert not follower.failed
    refused = "authorization action=read_session allowed=false reason=policy_denied"
    assert refused in world.log.checks()
    if not http:
        assert follower.error is not None and follower.error.args == ("policy_denied",)


async def test_a_revoked_entitlement_in_the_stream_keeps_its_own_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("batten.tether._follow.REUSE_SECONDS", 0.0)
    world = Spoken()
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, False)
        await settled(lambda: bool(follower.delivered))
        sending = asyncio.create_task(turn(runtime, session))
        await settled(lambda: len(follower.delivered) > 3)
        world.revoke()
        async with asyncio.timeout(5):
            await follower.task
        await asyncio.gather(sending, return_exceptions=True)
    assert "not_entitled gate=read_session" in [f[3] for f in world.log.of(GATE)]
    assert world.log.events() == follower.delivered


@FOLLOWERS
@pytest.mark.parametrize("row", ["stream=opened", "event=reply_text"])
async def test_an_event_whose_row_is_not_written_is_not_delivered(
    http: bool, row: str
) -> None:
    world = Spoken()
    world.log.fails = lambda status: status.endswith(row)
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, http)
        await turn(runtime, session)  # a follower's trouble is not the turn's
        async with asyncio.timeout(5):
            await follower.task
    assert follower.failed
    told = follower.delivered[: -1 if http else None]
    assert told == world.log.events() and "reply_text" not in told
    assert bool(told) == (row != "stream=opened")


async def test_a_row_that_hangs_ends_the_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("batten.tether._audit.WRITE_SECONDS", 0.05)
    world = Spoken()
    capture = world.log.capture

    async def hanging(*frame: Any) -> None:
        if " event=" in frame[3]:
            await asyncio.Event().wait()
        await capture(*frame)

    monkeypatch.setattr(world.log, "capture", hanging)
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, True)
        async with asyncio.timeout(5):
            await follower.task
    assert follower.delivered == ["stream_failed"]


@FOLLOWERS
async def test_an_events_row_has_the_attributes_of_one_lookup(http: bool) -> None:
    asked: list[AgentCall] = []

    async def attributes(call: AgentCall) -> Mapping[str, object]:
        asked.append(call)
        return {"engagement": "e-1"}

    world = Spoken(attributes)
    async with world.started() as (runtime, session):
        before = len(asked)
        follower = Follower(runtime, session, http)
        await settled(lambda: bool(follower.delivered))
        await asyncio.sleep(0.2)
        # The opening and each event, and over HTTP the two checks of the request.
        assert len(asked) - before == 1 + len(follower.delivered) + 2 * http
        assert all(c.session == session and c.actor == ADA for c in asked)
        await closed(follower)
    rows = [slots for status, slots in world.log.slots if " event=" in status]
    assert rows == [{"engagement": "e-1"}] * len(follower.delivered)


async def test_a_heartbeat_is_checked_and_has_no_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quick = partial(ApiSettings, heartbeat_seconds=0.05)
    monkeypatch.setattr("batten.tether._api.ApiSettings", quick)
    world = Spoken()
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, True)
        wire = follower.wire
        assert wire is not None
        await wire.shows(": heartbeat")
        rows, gates = len(world.log.checks()), len(world.hook)
        beats = wire.chunks.count(b": heartbeat")
        await settled(lambda: wire.chunks.count(b": heartbeat") > beats + 2)
        assert len(world.hook) >= gates + 4 and len(world.log.checks()) == rows
        world.on_hook = lambda _: False
        async with asyncio.timeout(5):
            await follower.task
    assert "allowed=false" in world.log.checks()[-1] and not follower.failed
