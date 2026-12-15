"""A publish the host cannot record: not sent, or perhaps already delivered."""

from __future__ import annotations

import pytest
from batten.capabilities import HostCapabilities, RealtimeBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.realtime import Broker, RealtimeError, channel
from test_realtime import SETTINGS, Capture, Gate, People


class Losing(Capture):
    """Cannot record one status."""

    def __init__(self, lose: str) -> None:
        super().__init__()
        self.lose = lose

    async def capture(self, actor, operation, invocation, status, mutation) -> None:
        if status == self.lose:
            raise RuntimeError("fabricated sink failure")
        await super().capture(actor, operation, invocation, status, mutation)


@pytest.mark.parametrize(
    ("lose", "code", "delivered"),
    [("started", "audit_unavailable", False), ("ok", "uncertain", True)],
)
async def test_a_publish_that_cannot_be_recorded(
    lose: str, code: str, delivered: bool
) -> None:
    broker = Broker(People())
    caps = HostCapabilities(
        Gate(), Losing(lose), SETTINGS, realtime=RealtimeBindingConfig(broker)
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    viewer = await broker.subscribe("invoices", "sam")
    with pytest.raises(RealtimeError) as refused:
        await channel(caps.context(scope), "invoices").publish({"id": "inv-1"})
    assert refused.value.code == code
    assert (await viewer.receive(0.01) is not None) == delivered
