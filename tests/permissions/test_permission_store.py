"""Store conformance: every `permissions.Store` behaves alike. The `postgres` case needs a
native PostgreSQL (integration tier)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from batten.permissions import (
    Approver,
    Draft,
    Event,
    Ledger,
    LiveGrants,
    PermissionsError,
    Policy,
    Store,
    canonical,
    digest,
)
from batten.permissions.sqlite import SqliteEventStore
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import PostgresEventStore
from pgsupport import SCHEMA

HOST = Draft(
    "egress/host/api.example.com",
    {"methods": ["GET"], "timeout_ms": 5000},
    True,
    "external",
)
OPS = Approver("ops", frozenset({"operator"}))
SHA = "a" * 64
AT = datetime(2026, 1, 1, tzinfo=UTC)

Factory = Callable[[], Store]


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)]
)
async def factory(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[Factory]:
    """Each call is a new handle on the same state, so restarts and second instances are
    written once."""
    sources: list[ConnectionSource] = []
    if request.param == "sqlite":

        def sqlite() -> Store:
            return SqliteEventStore(tmp_path / "ledger.db")

        yield sqlite
        return
    database = request.getfixturevalue("store_database")
    keys = request.getfixturevalue("ledger_keys")

    def postgres() -> Store:
        source = ConnectionSource(SourceSettings(database, SCHEMA, max_size=2))
        sources.append(source)
        return PostgresEventStore(source, keys=keys)

    yield postgres
    for source in sources:
        await source.aclose()


def chain(count: int, head: str = "", start: int = 0) -> list[Event]:
    events = []
    for n in range(start + 1, start + count + 1):
        body = {"n": n, "text": "é ", "big": 10**20, "f": 1.0, "z": {"b": 1, "a": 2}}
        head = digest([head, n, AT.isoformat(), "requested", f"s{n}", "actor", body])
        events.append(
            Event(n, AT.isoformat(), "requested", f"s{n}", "actor", body, "", head)
        )
    return events


async def test_append_then_read_in_order_with_after_and_limit(factory: Factory):
    store = factory()
    assert await store.read(0, 10) == []
    events = chain(5)
    await store.append(0, events[:3])
    await store.append(3, events[3:])
    again = factory()
    assert list(await again.read(0, 10)) == events
    assert [e.seq for e in await again.read(2, 2)] == [3, 4]
    assert await again.read(5, 10) == []


async def test_a_stale_expectation_is_a_conflict_and_changes_nothing(factory: Factory):
    store = factory()
    events = chain(3)
    await store.append(0, events[:2])
    for expected, batch in ((0, events[:1]), (1, events[1:2]), (5, events[2:])):
        with pytest.raises(PermissionsError) as caught:
            await store.append(expected, batch)
        assert caught.value.code == "approval_conflict"
    assert list(await store.read(0, 10)) == events[:2]


async def test_two_writers_with_the_same_expectation_have_one_winner(factory: Factory):
    one, two = factory(), factory()
    results = await asyncio.gather(
        one.append(0, chain(1)), two.append(0, chain(1)), return_exceptions=True
    )
    assert sum(r is None for r in results) == 1
    assert (
        sum(
            isinstance(r, PermissionsError) and r.code == "approval_conflict"
            for r in results
        )
        == 1
    )
    assert len(await factory().read(0, 10)) == 1


async def test_text_that_is_digested_comes_back_exactly(factory: Factory):
    store = factory()
    events = chain(1)
    await store.append(0, events)
    (back,) = await factory().read(0, 10)
    assert back == events[0] and canonical(back.body) == canonical(events[0].body)
    assert back.body["big"] == 10**20 and isinstance(back.body["f"], float)


async def test_the_ledger_over_the_store_is_durable_and_verifies(factory: Factory):
    ledger = Ledger(factory(), Policy(), lambda: AT)
    (host,) = await ledger.submit(
        "review-queue", "r1", SHA, [HOST], requested_by="author"
    )
    await ledger.decide(host.id, "approve", OPS, decision_id="d", expected_version=1)
    assert await ledger.verify()
    other = Ledger(factory(), Policy(), lambda: AT)
    grants = await other.grants("review-queue", "r1")
    assert grants.status(HOST.key) == "approved"
    assert json.dumps([e.seq for e in await other.events(0, 100)]) == "[1, 2, 3]"


async def test_concurrent_ledgers_never_fork_the_history(factory: Factory):
    ledgers = [Ledger(factory(), Policy(), lambda: AT) for _ in range(3)]
    drafts = [Draft(f"realtime/channel/c{n}", {}, True, "routine") for n in range(6)]
    results = await asyncio.gather(
        *(
            ledgers[n % 3].submit(
                f"app{n}", "r1", SHA, drafts[n : n + 1], requested_by="x"
            )
            for n in range(6)
        ),
        return_exceptions=True,
    )
    # A submit may give up with approval_conflict after five attempts; every one that
    # returned is in the log, and the log never forks.
    done = [n for n, r in enumerate(results) if not isinstance(r, BaseException)]
    assert done and all(
        isinstance(r, PermissionsError) and r.code == "approval_conflict"
        for r in results
        if isinstance(r, BaseException)
    )
    assert await ledgers[0].verify()
    events = await ledgers[0].events(0, 100)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert len(events) >= len(done)
    n = done[0]
    live = LiveGrants(ledgers[1], f"app{n}", "r1")
    assert await live.status(drafts[n].key) == "pending"


def linked(*bodies: dict[str, object], at: str = AT.isoformat()) -> list[Event]:
    """A valid chain of one event per body, all stamped `at`."""
    events, head = [], ""
    for n, body in enumerate(bodies, 1):
        head = digest([head, n, at, "requested", f"s{n}", "actor", body])
        events.append(Event(n, at, "requested", f"s{n}", "actor", body, "", head))
    return events


CASES = {
    "nul-escaped-in-body": linked({"t": "a\x00b"}),
    "big-integers": linked({"a": 2**53 + 1, "b": -(2**63) - 1, "c": 10**30}),
    "floats": linked({"a": 1.0, "b": 1e22, "c": 1e-7, "d": 0.1 + 0.2, "e": -0.0}),
    "non-ascii": linked({"é": "ß", "k": "  日本語😀"}),
    "empty-strings": linked({"": "", "a": ""}),
    "long-text": linked({"t": "x" * 200_000}),
    "microseconds": linked({}, at="2026-01-01T00:00:00.123456+00:00"),
    "equal-timestamps": linked(
        *(cast("dict[str, object]", {"n": n}) for n in range(5))
    ),
}


@pytest.mark.parametrize("name", list(CASES))
async def test_values_that_differ_between_engines_read_back_exactly(
    factory: Factory, name: str
):
    """Every store takes these and returns them unchanged, in the same order."""
    events = CASES[name]
    await factory().append(0, events)
    back = list(await factory().read(0, 1000))
    assert back == events
    assert [canonical(e.body) for e in back] == [canonical(e.body) for e in events]


async def test_a_nul_in_a_text_field_is_refused_the_same_way_by_every_store(
    factory: Factory,
):
    """SQLite stores NUL in text; PostgreSQL cannot. The ledger refuses it before either
    store sees it, so neither holds a record the other could not."""
    ledger = Ledger(factory(), Policy(), lambda: AT)
    with pytest.raises(PermissionsError) as caught:
        await ledger.submit("review-queue", "r1", SHA, [HOST], requested_by="a\x00b")
    assert caught.value.code == "invalid_request"
    assert await factory().read(0, 10) == []
