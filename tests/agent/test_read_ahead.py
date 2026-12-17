"""Text that arrives while a gate runs is handed over as one piece, under one gate."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

import pytest
from agent_support import Frames, binding
from batten.capabilities import ModelBindingConfig
from batten.model import AliasBinding, AliasSpec, Budget, Spend
from batten.tether import AgentRequest, AliasModel, TetherBackend, _ahead
from entitled import ADA
from test_follower_records import FOLLOWERS, Follower, Spoken, closed, settled, turn
from test_model_alias import reply, request
from tether.client import (
    ModelExecutionLimits,
    ModelRequest,
    ModelResponse,
    ModelUnavailable,
    StreamItem,
    TextDelta,
)
from tether.engine.attempts import JournalAttemptRecorder
from tether.models.testing import ListAttemptRecorder
from tether.models.testing.scripted import observe_fixture, prepare_fixture

WORDS = [f"word{n} " for n in range(6)]
ANSWER = "".join(WORDS)


class Port:
    """Sends the first piece, and the rest once `more` is set."""

    provider = "fabricated"

    def __init__(
        self, pieces: list[str] = WORDS, error: Exception | None = None
    ) -> None:
        self.pieces, self.error, self.more = pieces, error, asyncio.Event()
        self.sent, self.ended, self.closed = 0, False, False

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        identity = await prepare_fixture(request)
        text = "".join(self.pieces)
        try:
            for piece in self.pieces:
                yield TextDelta(text=piece, identity=identity)
                self.sent += 1
                await self.more.wait()
            if self.error is not None:
                raise self.error
            self.ended = True
            response = ModelResponse(content=text, finish_reason="stop")
            await observe_fixture(request, identity, response, self.provider)
            yield response
        finally:
            self.closed = True


def aliased(port: Port) -> tuple[AliasModel, Frames]:
    frames = Frames()
    bound = AliasBinding("fabricated-model", TetherBackend(port), Budget(10_000))
    binding = ModelBindingConfig({"assistant": bound}, Spend())

    async def guard(_: str) -> bool:
        return True

    return AliasModel(binding, [AliasSpec("assistant")], frames, guard), frames


async def quiet() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def texts(items: list[StreamItem]) -> list[str]:
    return [i.text for i in items if isinstance(i, TextDelta)]


async def test_the_first_piece_is_not_held_back_and_what_waits_is_joined() -> None:
    port = Port()
    model, _ = aliased(port)
    stream = model.stream(request())
    async with asyncio.timeout(5):
        first = await anext(stream)  # nothing else has been sent yet
        port.more.set()
        await quiet()
        rest = [item async for item in stream]
    assert texts([first, *rest]) == [WORDS[0], "".join(WORDS[1:])]
    assert isinstance(rest[-1], ModelResponse) and rest[-1].content == ANSWER
    assert len(rest) == 2 and port.closed


async def test_the_provider_records_its_answer_after_the_text_before_it() -> None:
    """The journal's order is that of a stream that is not read ahead."""
    value = request()
    recorder = ListAttemptRecorder(value.tags)
    port = Port()
    model, _ = aliased(port)
    stream = model.stream(value.model_copy(update={"attempts": recorder}))
    async with asyncio.timeout(5):
        await anext(stream)
        port.more.set()
        await quiet()
        assert port.ended and not recorder.observed
        await anext(stream)  # the rest, whose gate now runs
        await quiet()
        assert not recorder.observed
        assert isinstance(await anext(stream), ModelResponse)
    assert len(recorder.observed) == 1


async def test_an_error_comes_after_the_text_before_it() -> None:
    port = Port(error=ModelUnavailable("transport_error"))
    port.more.set()
    model, _ = aliased(port)
    found: list[StreamItem] = []
    with pytest.raises(ModelUnavailable, match="transport_error"):
        async for item in model.stream(request()):
            found.append(item)
    assert "".join(texts(found)) == ANSWER


async def test_a_closed_call_closes_the_providers_stream() -> None:
    port = Port()
    model, frames = aliased(port)
    stream = model.stream(request())
    await anext(stream)
    assert isinstance(stream, AsyncGenerator)
    await stream.aclose()
    assert port.closed and port.sent == 1
    assert [f[3] for f in frames.items] == ["started", "unavailable"]


async def test_a_cancelled_call_closes_the_providers_stream() -> None:
    port = Port()
    model, _ = aliased(port)

    async def read() -> None:
        async for _ in model.stream(request()):
            pass

    reading = asyncio.create_task(read())
    await settled(lambda: port.sent == 1)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert port.closed


async def test_what_is_read_ahead_and_what_is_joined_are_bounded() -> None:
    """Tether drops a follower's text when one event is too long."""
    port = Port(["x" * 400] * 200)
    port.more.set()
    model, _ = aliased(port)
    stream = model.stream(request())
    found = [await anext(stream)]
    await quiet()
    assert port.sent <= 2 * _ahead.AHEAD + 1
    found += [item async for item in stream]
    assert "".join(texts(found)) == "x" * 80_000
    assert {len(t) for t in texts(found)} <= {400, 800}


async def test_a_long_piece_passes_as_the_provider_sent_it() -> None:
    """The limit is on what is joined. Text is never split."""
    long = "x" * (2 * _ahead.JOINED)
    port = Port(["a", long, "b", "c"])
    model, _ = aliased(port)
    stream = model.stream(request())
    found = [await anext(stream)]
    port.more.set()
    await quiet()
    found += [item async for item in stream]
    assert texts(found) == ["a", long, "bc"]


async def test_text_of_two_attempts_is_not_joined() -> None:
    recorder = ListAttemptRecorder(request().tags)
    one, two = await recorder.reserve(), await recorder.reserve()

    class Two:
        provider = "fabricated"

        async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
            for identity in (one, one, two):
                yield TextDelta(text="a", identity=identity)
            yield reply("aaa")

    items = [item async for item in _ahead.read_ahead(Two(), request())]
    assert texts(items) == ["aa", "a"]


TEXT: ContextVar[bool] = ContextVar("text_gate", default=False)


class Held(Spoken):
    """The gate of the first piece waits until the model has sent its whole answer. `refused` is
    the gate that then says no."""

    def __init__(self, refused: int | None = None) -> None:
        super().__init__()
        self.talking = self.port = Port()
        self.refused, self.gates = refused, 0

    async def authorize(self, request: AgentRequest) -> bool:
        if not TEXT.get():
            return await super().authorize(request)
        self.gates += 1
        self.port.more.set()
        await settled(lambda: self.port.ended)
        return self.refused != self.gates - 1


@pytest.fixture
def disclosed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each text Tether asks a gate for, which it does before anyone can see the text."""
    asked: list[str] = []
    disclose = JournalAttemptRecorder.disclose_delta

    async def marked(self: Any, identity: Any, text: str) -> None:
        asked.append(text)
        token = TEXT.set(True)
        try:
            await disclose(self, identity, text)
        finally:
            TEXT.reset(token)

    monkeypatch.setattr(JournalAttemptRecorder, "disclose_delta", marked)
    return asked


@FOLLOWERS
async def test_text_that_arrives_during_a_gate_is_delivered_under_the_next_one(
    http: bool, disclosed: list[str]
) -> None:
    world = Held()
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, http)
        await settled(lambda: bool(follower.delivered))
        await turn(runtime, session)
        await settled(lambda: follower.said == ANSWER)
        await asyncio.sleep(0.2)
        await closed(follower)
    assert disclosed == [WORDS[0], "".join(WORDS[1:])] and world.gates == 2
    # One required row for each event, as before: there are fewer events.
    assert world.log.events() == follower.delivered
    assert 1 <= follower.delivered.count("reply_text") <= 2


@FOLLOWERS
@pytest.mark.parametrize("refused", [0, 1])
async def test_a_refusal_delivers_none_of_the_text_that_waited(
    http: bool, refused: int, disclosed: list[str]
) -> None:
    world = Held(refused)
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, http)
        await settled(lambda: bool(follower.delivered))
        sent = await runtime.client(ADA).send(session, "hello")
        result = await sent.result()
        await asyncio.sleep(0.2)
        await closed(follower)
    assert result.stop_reason != "final" and world.port.closed
    assert world.gates == len(disclosed) == refused + 1
    assert follower.said == "".join(WORDS[:refused])
    assert "reply_reset" not in follower.delivered
    assert world.log.events() == follower.delivered


class Stuck(Held):
    """The second gate, for all the text that waited, never answers."""

    async def authorize(self, request: AgentRequest) -> bool:
        allowed = await super().authorize(request)
        if TEXT.get() and self.gates == 2:
            await asyncio.Event().wait()
        return allowed


@FOLLOWERS
@pytest.mark.parametrize("reason", ["cancelled", "outage"])
async def test_a_call_that_is_closed_drops_the_text_that_waited(
    http: bool, reason: str, disclosed: list[str]
) -> None:
    """The turn is cancelled, or the model's time runs out. A follower is told to drop what it
    was given of the reply, and never sees the rest."""
    world = Stuck()
    if reason == "outage":
        limits = ModelExecutionLimits(request_timeout_seconds=0.5)
        world.config = replace(binding(), model_limits=limits)
    async with world.started() as (runtime, session):
        follower = Follower(runtime, session, http)
        await settled(lambda: bool(follower.delivered))
        client = runtime.client(ADA)
        sent = await client.send(session, "hello")
        await settled(lambda: world.gates == 2 and bool(follower.said))
        if reason == "cancelled":
            assert await client.cancel(session)
        await settled(lambda: "reply_reset" in follower.delivered)
        await asyncio.gather(sent.result(), return_exceptions=True)
        await asyncio.sleep(0.2)
        await closed(follower)
    assert disclosed == [WORDS[0], "".join(WORDS[1:])] and world.port.closed
    assert follower.said == WORDS[0] and follower.resets == [reason]
    assert world.log.events() == follower.delivered
