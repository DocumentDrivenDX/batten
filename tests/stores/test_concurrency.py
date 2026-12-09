"""Several instances of the permission ledger on one database."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from batten.permissions import Draft, Event, Ledger, PermissionsError, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import PostgresEventStore
from pgsupport import SCHEMA

pytestmark = pytest.mark.integration
SHA = "a" * 64


def applied(event: Event) -> str:
    request = event.body["request"]
    assert isinstance(request, dict)
    return f"{request['application']}/{request['revision']}"


async def test_four_instances_make_twenty_five_decisions_each(
    store_database, ledger_keys
):
    sources = [
        ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=2))
        for _ in range(4)
    ]
    ledgers = [
        Ledger(
            PostgresEventStore(s, keys=ledger_keys), Policy(), lambda: datetime.now(UTC)
        )
        for s in sources
    ]
    won: list[str] = []
    conflicts = 0

    async def worker(index: int) -> None:
        nonlocal conflicts
        for n in range(25):
            draft = Draft(f"realtime/channel/w{index}n{n}", {}, True, "routine")
            try:
                await ledgers[index].submit(
                    f"app{index}", f"r{n}", SHA, [draft], requested_by="x"
                )
                won.append(f"app{index}/r{n}")
            except PermissionsError as error:
                # Five lost races in a row is allowed to give up; nothing else is.
                assert error.code == "approval_conflict"
                conflicts += 1

    await asyncio.gather(*(worker(i) for i in range(4)))
    assert await ledgers[0].verify()
    log = await ledgers[0].events(0, 1000)
    assert [e.seq for e in log] == list(range(1, len(log) + 1))
    present = {applied(e) for e in log if e.kind == "requested"}
    assert set(won) <= present and len(won) + conflicts == 100
    for source in sources:
        await source.aclose()
