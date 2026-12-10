"""Conformance cases for a `SendLedger`: the in-memory ledger and the PostgreSQL ledger
(integration tier) run the same cases."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from batten.notify import Limits, NotifyError, Receipt, Reservation
from batten.notify.memory import MemorySendLedger
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.notify import PostgresSendLedger
from pgsupport import SCHEMA


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture(
    params=["memory", pytest.param("postgres", marks=pytest.mark.integration)]
)
async def ledger(request, clock):
    if request.param == "memory":
        yield MemorySendLedger(clock)
        return
    database = request.getfixturevalue("store_database")
    source = ConnectionSource(SourceSettings(database, SCHEMA, max_size=8))
    yield PostgresSendLedger(source, "test.app", clock=clock, prune_every=1)
    await source.aclose()


LIMITS = Limits(sends=100)


async def claim(
    ledger,
    key="k1",
    recipient="sam",
    template="welcome",
    limits=LIMITS,
    lease=60.0,
    channel="mail",
):
    return await ledger.claim(channel, key, recipient, template, limits, lease)


async def test_claim_then_commit_returns_a_receipt_and_a_replay_returns_it_unchanged(
    ledger, clock
):
    reservation = await claim(ledger)
    assert isinstance(reservation, Reservation)
    receipt = await ledger.commit(reservation, "p-1")
    assert (
        receipt.status == "accepted"
        and receipt.provider_id == "p-1"
        and receipt.accepted_at == clock.now
    )
    clock.now += timedelta(hours=1)
    assert await claim(ledger) == receipt
    assert await ledger.commit(reservation, "p-1") == receipt  # idempotent


async def test_the_same_key_with_other_content_is_invalid(ledger):
    await ledger.commit(await claim(ledger), "p")
    for other in ({"recipient": "alex"}, {"template": "other"}):
        with pytest.raises(NotifyError) as error:
            await claim(ledger, **other)
        assert (error.value.code, error.value.detail) == ("invalid_request", "key")


async def test_a_live_claim_is_in_flight_and_an_expired_one_is_reclaimed(ledger, clock):
    first = await claim(ledger, lease=60)
    with pytest.raises(NotifyError) as error:
        await claim(ledger)
    assert (error.value.code, error.value.detail) == ("backpressure", "in_flight")
    clock.now += timedelta(seconds=61)
    second = await claim(ledger)
    assert isinstance(second, Reservation) and second.token != first.token
    with pytest.raises(NotifyError, match="unavailable"):
        await ledger.commit(first, "late")
    assert (await ledger.commit(second, "p")).provider_id == "p"


async def test_an_expired_claim_is_not_taken_over_with_different_content(ledger, clock):
    await claim(ledger, lease=60)
    clock.now += timedelta(seconds=61)
    for other in ({"recipient": "alex"}, {"template": "other"}):
        with pytest.raises(NotifyError) as error:
            await claim(ledger, **other)
        assert (error.value.code, error.value.detail) == ("invalid_request", "key")
    assert isinstance(await claim(ledger), Reservation)  # same content reclaims


async def test_release_frees_the_key_at_once_and_is_idempotent(ledger):
    first = await claim(ledger)
    await ledger.release(first)
    await ledger.release(first)
    assert isinstance(await claim(ledger), Reservation)
    with pytest.raises(NotifyError, match="unavailable"):
        await ledger.commit(first, "p")


async def test_a_release_cannot_undo_an_accepted_key(ledger):
    reservation = await claim(ledger)
    receipt = await ledger.commit(reservation, "p")
    await ledger.release(reservation)
    assert await claim(ledger) == receipt


async def test_channel_window_refuses_at_the_limit_and_recovers(ledger, clock):
    limits = Limits(sends=2, window_seconds=60)
    for key in ("a", "b"):
        await ledger.commit(await claim(ledger, key, limits=limits), "p")
    with pytest.raises(NotifyError, match="backpressure"):
        await claim(ledger, "c", limits=limits)
    clock.now += timedelta(seconds=61)
    assert isinstance(await claim(ledger, "c", limits=limits), Reservation)


async def test_a_refused_claim_leaves_no_key_and_spends_no_token(ledger):
    limits = Limits(sends=100, per_recipient=1)
    await ledger.commit(await claim(ledger, "a", limits=limits), "p")
    with pytest.raises(NotifyError, match="backpressure"):
        await claim(
            ledger, "b", limits=limits
        )  # same recipient: refused by its own window
    # nothing was taken from the channel window by the refusal, and "b" is free to claim
    other = await claim(ledger, "b", recipient="alex", limits=limits)
    assert isinstance(other, Reservation)
    channel_only = Limits(sends=3)  # a and alex's b only: the refusal took nothing
    assert isinstance(
        await claim(ledger, "c", recipient="kim", limits=channel_only), Reservation
    )


async def test_per_recipient_and_daily_ceilings(ledger, clock):
    limits = Limits(sends=100, window_seconds=60, per_recipient=2, daily=3)
    await ledger.commit(await claim(ledger, "a", limits=limits), "p")
    await ledger.commit(await claim(ledger, "b", limits=limits), "p")
    with pytest.raises(NotifyError, match="backpressure"):
        await claim(ledger, "c", limits=limits)
    await ledger.commit(await claim(ledger, "c", recipient="alex", limits=limits), "p")
    clock.now += timedelta(seconds=120)  # windows recover, the day does not
    with pytest.raises(NotifyError, match="backpressure"):
        await claim(ledger, "d", limits=limits)
    clock.now += timedelta(days=1)
    assert isinstance(await claim(ledger, "d", limits=limits), Reservation)


async def test_windows_are_per_channel(ledger):
    limits = Limits(sends=1)
    await claim(ledger, "a", limits=limits, channel="mail")
    assert isinstance(
        await claim(ledger, "a", limits=limits, channel="chat"), Reservation
    )


async def test_odd_recipients_round_trip(ledger):
    for who in ("a\u0000b", "été-ü", "x" * 256):
        receipt = await ledger.commit(await claim(ledger, who, recipient=who), "p")
        assert receipt.recipient == who


async def test_concurrent_claims_of_one_key_give_one_reservation(ledger):
    results = await asyncio.gather(
        *(claim(ledger) for _ in range(10)), return_exceptions=True
    )
    assert sum(isinstance(r, Reservation) for r in results) == 1
    assert all(isinstance(r, (Reservation, NotifyError)) for r in results)


async def test_capacity_evicts_only_accepted_keys(clock):
    small = MemorySendLedger(clock, capacity=2)
    held = await claim(small, "held")
    for key in ("a", "b", "c"):
        await small.commit(await claim(small, key), "p")
    assert isinstance(held, Reservation)
    with pytest.raises(NotifyError) as error:
        await claim(small, "held")
    assert error.value.detail == "in_flight"


@pytest.mark.parametrize(
    "bad",
    [
        dict(sends=0),
        dict(window_seconds=0),
        dict(per_recipient=0),
        dict(daily=-1),
        dict(sends=True),
    ],
)
def test_limits_must_be_positive(bad):
    with pytest.raises(ValueError):
        Limits(**bad)


def test_receipt_type_is_exported():
    assert Receipt
