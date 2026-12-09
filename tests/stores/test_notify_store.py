"""The PostgreSQL send ledger across instances. The shared cases are in
`tests/notify/test_send_ledger.py`; these need several connection sources."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from batten.notify import Limits, NotifyError, Receipt, Reservation
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.notify import PostgresSendLedger
from pgsupport import SCHEMA

pytestmark = pytest.mark.integration
NOW = datetime(2026, 1, 1, tzinfo=UTC)


async def claim(
    ledger, key, recipient="sam", limits=Limits(sends=1000), channel="mail"
):
    return await ledger.claim(channel, key, recipient, "welcome", limits, 60.0)


@pytest.fixture
async def make(store_database):
    sources: list[ConnectionSource] = []

    def build(**options):
        source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
        sources.append(source)
        return PostgresSendLedger(source, "test.app", clock=lambda: NOW, **options)

    yield build
    for source in sources:
        await source.aclose()


async def test_a_second_instance_sees_the_first_receipt(make):
    first, second = make(), make()
    receipt = await first.commit(await claim(first, "k"), "p-1")
    assert await claim(second, "k") == receipt


async def test_ten_concurrent_claims_of_one_key_across_instances_give_one(make):
    ledgers = [make(), make()]
    results = await asyncio.gather(
        *(claim(ledgers[n % 2], "k") for n in range(10)), return_exceptions=True
    )
    assert sum(isinstance(r, Reservation) for r in results) == 1
    assert all(
        isinstance(r, NotifyError) and r.detail == "in_flight"
        for r in results
        if not isinstance(r, Reservation)
    )


async def test_the_channel_window_holds_across_instances(make):
    ledgers = [make() for _ in range(4)]
    limits = Limits(sends=40, window_seconds=3600)

    async def one(n: int):
        try:
            return await claim(ledgers[n % 4], f"k{n}", f"r{n}", limits)
        except NotifyError as error:
            return error

    results = await asyncio.gather(*(one(n) for n in range(100)))
    assert sum(isinstance(r, Reservation) for r in results) == 40
    assert all(r.code == "backpressure" for r in results if isinstance(r, NotifyError))


async def test_the_per_recipient_ceiling_holds_across_instances(make):
    ledgers = [make() for _ in range(4)]
    limits = Limits(sends=1000, window_seconds=3600, per_recipient=5)
    results = await asyncio.gather(
        *(claim(ledgers[n % 4], f"k{n}", "sam", limits) for n in range(20)),
        return_exceptions=True,
    )
    assert sum(isinstance(r, Reservation) for r in results) == 5


async def test_a_crashed_claim_is_reclaimed_by_another_instance_after_the_lease(
    store_database,
):
    clock = {"now": NOW}
    sources = [
        ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=2))
        for _ in range(2)
    ]
    first, second = (
        PostgresSendLedger(s, "test.app", clock=lambda: clock["now"]) for s in sources
    )
    try:
        lost = await claim(first, "k")  # the instance dies before commit
        with pytest.raises(NotifyError, match="backpressure"):
            await claim(second, "k")
        clock["now"] += timedelta(seconds=61)
        taken = await claim(second, "k")
        assert isinstance(taken, Reservation) and taken.token != lost.token
        assert isinstance(await second.commit(taken, "p"), Receipt)
        with pytest.raises(NotifyError, match="unavailable"):
            await first.commit(lost, "late")  # the duplicate window, as documented
    finally:
        for source in sources:
            await source.aclose()


async def test_scopes_do_not_share_keys(store_database):
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=2))
    try:
        one, two = (
            PostgresSendLedger(source, scope, clock=lambda: NOW)
            for scope in ("test.one", "test.two")
        )
        await one.commit(await claim(one, "k"), "p")
        assert isinstance(await claim(two, "k"), Reservation)
    finally:
        await source.aclose()


async def test_accepted_keys_past_retention_are_pruned_and_send_again(store_database):
    clock = {"now": NOW}
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=2))
    ledger = PostgresSendLedger(
        source, "test.app", clock=lambda: clock["now"], retention_days=1, prune_every=1
    )
    try:
        await ledger.commit(await claim(ledger, "old"), "p")
        clock["now"] += timedelta(days=2)
        await claim(ledger, "other")  # the claim path prunes
        assert isinstance(await claim(ledger, "old"), Reservation)
    finally:
        await source.aclose()


async def test_an_unreachable_store_is_unavailable_with_no_native_text():
    source = ConnectionSource(
        SourceSettings("host=/nonexistent dbname=x", SCHEMA, acquire_timeout_s=0.3)
    )
    ledger = PostgresSendLedger(source, "test.app")
    try:
        with pytest.raises(NotifyError) as error:
            await claim(ledger, "k")
        assert (error.value.code, error.value.detail) == ("unavailable", "mail")
        assert error.value.__cause__ is None
    finally:
        await source.aclose()


def test_retention_and_prune_settings_are_checked():
    source = ConnectionSource(SourceSettings("host=unused"))
    with pytest.raises(ValueError):
        PostgresSendLedger(source, "test.app", retention_days=0)
    with pytest.raises(ValueError):
        PostgresSendLedger(source, "test.app", retention_days=366)
    with pytest.raises(ValueError):
        PostgresSendLedger(source, "test.app", prune_every=0)
