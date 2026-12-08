"""What only the database shows for the platform ledger: one claim wins, receipts are
append-only, `latest` survives a new process, and the lease is held in database time."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from batten.platform import AssetError, Receipt
from batten.postgres import ConnectionSource, StoreFamily, StoreUnavailable
from batten.postgres.platform import PostgresLedger
from pgsupport import SCHEMA, q

pytestmark = pytest.mark.integration


def receipt(id: str, request: str, status: str = "applied", **extra) -> Receipt:
    return Receipt(
        id,
        request,
        "",
        "m1",
        "p",
        "prov",
        "lab",
        status,
        {"a": "d"},
        {},
        "ana",
        "ops",
        "mac",
        **extra,
    )


async def test_exactly_one_of_many_claims_wins(store_family: StoreFamily):
    ledgers = [
        PostgresLedger(store_family.source, store_family.scope) for _ in range(5)
    ]
    won = await asyncio.gather(*(ledger.claim("req-1", "plan") for ledger in ledgers))
    assert won.count(True) == 1
    assert await ledgers[0].find("req-1") == ("plan", None)


async def test_latest_is_the_newest_receipt_for_the_manifest_and_environment(
    store_family: StoreFamily,
):
    ledger = PostgresLedger(store_family.source, store_family.scope)
    await ledger.settle(receipt("r-a", "q1", "unsettled"))
    await ledger.settle(receipt("r-b", "q1", operations={"p": "op-1"}))
    await ledger.settle(receipt("r-c", "q2", phases={"p/x": "done"}))
    other = PostgresLedger(
        store_family.source, store_family.scope
    )  # a restarted process
    found = await other.latest("m1", "lab")
    assert found is not None and found.operation_id == "q2"
    assert found.phases == {"p/x": "done"}
    assert (
        await other.latest("m1", "prod") is None
        and await other.latest("m2", "lab") is None
    )
    first = await ledger.find("q1")
    assert first is None  # only `claim` creates a request row


async def test_the_runtime_role_cannot_change_or_remove_a_receipt(
    store_family: StoreFamily,
):
    ledger = PostgresLedger(store_family.source, store_family.scope)
    await ledger.claim("q1", "p")
    await ledger.settle(receipt("r-a", "q1"))
    for text in (
        "UPDATE {}.platform_receipts SET body = 'x'",
        "DELETE FROM {}.platform_receipts",
        "UPDATE {}.platform_requests SET plan = 'x'",
        "DELETE FROM {}.platform_requests",
    ):

        async def work(cur, text=text):
            await cur.execute(q(text.format(f'"{SCHEMA}"')))

        with pytest.raises(StoreUnavailable):
            await store_family.source.run(work, retry=False)


async def test_a_lease_is_exclusive_until_it_expires_in_database_time(
    store_family: StoreFamily,
):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    clock = [now]
    ledger = PostgresLedger(
        store_family.source, store_family.scope, clock=lambda: clock[0]
    )
    assert await ledger.lease("lab", "a", 60)
    assert not await ledger.lease("lab", "b", 60)
    assert await ledger.lease("lab", "a", 60)
    clock[0] = now + timedelta(seconds=61)
    assert await ledger.lease("lab", "b", 60)
    await ledger.release("lab", "a")  # not the holder: no effect
    assert not await ledger.lease("lab", "a", 60)
    await ledger.release("lab", "b")
    assert await ledger.lease("lab", "a", 60)


async def test_a_database_failure_is_capability_unavailable(store_family: StoreFamily):
    class Down:
        settings = store_family.source.settings

        async def run(self, work, *, retry=True):
            raise StoreUnavailable

    ledger = PostgresLedger(cast("ConnectionSource", Down()), "x")
    with pytest.raises(AssetError, match="capability_unavailable"):
        await ledger.claim("q", "p")
