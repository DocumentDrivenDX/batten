"""CONTRACT-035 rule 6 of the decision: the read gates of one `TurnHandle.result()` call may reuse
an allowed decision for one second. The clock is fabricated."""

from __future__ import annotations

import pytest
from batten.tether import AgentRequest
from batten.tether._follow import Reuse
from entitled import ADA
from test_follower_reuse import Clock, Reading
from test_follower_reuse import clock as clock  # the fixture
from test_session_entitlements import AGENT, A
from tether.client import ExecutionDenied


async def test_one_read_of_a_result_asks_once_and_the_next_asks_again(
    clock: Clock,
) -> None:
    world = Reading()
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        turn = await runtime.client(ADA).send(session, "hello")
        await turn.result()
        for stop in (world.revoke, world.fail):
            for _ in range(2):
                world.reads = 0
                world.hook.clear()
                assert (await turn.result()).stop_reason == "final"
                assert world.reads == 1 and len(world.hook) > 5
            stop()
            for _ in range(2):  # the clock stands still, and each call asks
                world.reads = 0
                with pytest.raises(ExecutionDenied):
                    await turn.result()
                assert world.reads == 1
            world.restore()


async def test_a_refusal_is_not_kept_for_a_later_gate_of_a_result(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal ends its call, so the calls here share one `Reuse`: a refusal kept in it would
    answer the next call."""
    world = Reading()
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        turn = await runtime.client(ADA).send(session, "hello")
        await turn.result()
        shared = Reuse()
        monkeypatch.setattr("batten.tether._session.Reuse", lambda: shared)
        for stop in (world.revoke, world.fail):
            world.reads = 0
            stop()
            for asked in (1, 2):
                with pytest.raises(ExecutionDenied):
                    await turn.result()
                assert world.reads == asked
            world.restore()
            for _ in range(2):  # the allowed answer is kept, so the two did share
                assert (await turn.result()).stop_reason == "final"
                assert world.reads == 3
            clock.now += 1


@pytest.mark.parametrize(("later", "refused"), [(0.99, False), (1.0, True)])
async def test_a_result_that_takes_long_is_refused_a_second_after_a_revocation(
    clock: Clock, later: float, refused: bool
) -> None:
    """However long one call lives, as one that waits for a turn does."""
    world = Reading()
    async with world.stored() as (runtime, _):
        session = await runtime.start_session(ADA, AGENT, A)
        turn = await runtime.client(ADA).send(session, "hello")
        await turn.result()
        world.hook.clear()

        def revoke(_: AgentRequest) -> bool:
            if len(world.hook) == 1:
                world.revoke()
                clock.now += later
            return True

        world.on_hook = revoke
        if refused:
            with pytest.raises(ExecutionDenied, match="policy_denied"):
                await turn.result()
            assert len(world.hook) == 1
        else:
            assert (await turn.result()).stop_reason == "final"
