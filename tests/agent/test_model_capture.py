"""An agent's model call the host cannot record: a refusal keeps its reason, a cancelled call
stays cancelled, and anything else is `audit_unavailable`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from agent_support import Frames
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor
from batten.model import AliasBinding, AliasSpec, Budget, Spend
from batten.tether import AliasModel, TetherBackend
from test_model_alias import drain, reply, request
from tether.client import ModelAttemptDenied, ModelRequest, StreamItem, TextDelta


class Losing(Frames):
    """Records `keep` frames, then fails."""

    def __init__(self, keep: int) -> None:
        super().__init__()
        self.keep = keep

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if len(self.items) >= self.keep:
            raise RuntimeError("fabricated sink failure")
        await super().capture(actor, operation, invocation, status, mutation)


class Port:
    """Answers, or ends the call with `error`."""

    provider = "fabricated"

    def __init__(
        self, error: BaseException | None = None, before: StreamItem | None = None
    ) -> None:
        self.error, self.before, self.calls = error, before, 0

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        if self.before is not None:
            yield self.before
        yield reply()


def model(
    port: Port, keep: int, *, allowed: bool = True, frames: Losing | None = None
) -> AliasModel:
    binding = ModelBindingConfig(
        {"assistant": AliasBinding("m", TetherBackend(port), Budget(10_000))}, Spend()
    )

    async def guard(operation: str) -> bool:
        return allowed

    return AliasModel(binding, [AliasSpec("assistant")], frames or Losing(keep), guard)


@pytest.mark.parametrize(
    ("error", "keep", "allowed", "reason", "calls"),
    [
        (None, 0, False, "permission_denied", 0),
        (None, 0, True, "audit_unavailable", 0),
        (None, 1, True, "audit_unavailable", 1),
        (RuntimeError("fabricated transport text"), 1, True, "audit_unavailable", 1),
        (ModelAttemptDenied("rate_limited"), 1, True, "rate_limited", 1),
    ],
)
async def test_a_lost_record_never_hides_a_refusal(
    error: Exception | None, keep: int, allowed: bool, reason: str, calls: int
) -> None:
    port = Port(error)
    with pytest.raises(ModelAttemptDenied) as refused:
        await drain(model(port, keep, allowed=allowed), request())
    assert refused.value.reason == reason
    assert port.calls == calls


async def test_a_lost_record_never_hides_a_cancellation() -> None:
    with pytest.raises(asyncio.CancelledError):
        await drain(model(Port(asyncio.CancelledError()), 1), request())


async def test_the_response_is_held_until_the_ending_is_recorded() -> None:
    """Asked for one item only, as a caller that closes the stream early would."""
    stream = model(Port(), 1).stream(request())
    with pytest.raises(ModelAttemptDenied) as refused:
        await anext(stream)
    assert refused.value.reason == "audit_unavailable"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)

    frames = Losing(2)
    stream = model(Port(), 2, frames=frames).stream(request())
    assert await anext(stream) == reply()
    assert [f[3] for f in frames.items] == ["started", "ok in=11 out=7"]
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_text_streams_before_the_ending_but_the_response_does_not() -> None:
    text = TextDelta(text="Fabricated")
    stream = model(Port(before=text), 1).stream(request())
    assert await anext(stream) == text
    with pytest.raises(ModelAttemptDenied, match="audit_unavailable"):
        await anext(stream)
