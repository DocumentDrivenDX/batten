"""Login pins on PostgreSQL: whose a login is, shared by every instance, and released only by
the owner of the schema."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from batten.postgres import ConnectionSource, SourceSettings, StoreUnavailable
from batten.postgres.identity import COMPONENT, Pin, PostgresPins, pinned, release
from pgsupport import LOGIN, PROVISIONER, SCHEMA, PgServer, q

pytestmark = pytest.mark.integration
ANA = "user:ana@example.org"
START = datetime(2026, 1, 1, tzinfo=UTC)


async def test_a_login_stays_with_the_first_person_who_used_it(store_family) -> None:
    now = [START]
    pins = PostgresPins(store_family.source, store_family.scope, clock=lambda: now[0])
    assert await pins.admit(ANA, "11")
    now[0] += timedelta(hours=1)
    again = PostgresPins(store_family.source, store_family.scope, clock=lambda: now[0])
    assert await again.admit(ANA, "11")
    assert not await again.admit(ANA, "22")  # the login passed to somebody else
    assert await again.admit(ANA, "11")  # and the refusal changed nothing
    assert await PostgresPins(store_family.source, "other.app").admit(ANA, "22")


async def test_two_people_who_meet_a_new_login_at_once_do_not_both_get_it(
    store_family,
) -> None:
    pins = PostgresPins(store_family.source, store_family.scope)
    for login in range(5):
        subject = f"user:p{login}@example.org"
        won = await asyncio.gather(*(pins.admit(subject, u) for u in ("11", "22")))
        assert sorted(won) == [False, True]


async def test_an_approved_roster_replaces_a_pin_and_outlives_its_entry(
    pg_server: PgServer, new_database: Callable[[bool], str]
) -> None:
    database = new_database(True)
    admin = pg_server.conninfo(PROVISIONER, database)
    source = ConnectionSource(
        SourceSettings(pg_server.conninfo(LOGIN, database), SCHEMA)
    )
    try:
        await source.prepare([COMPONENT])
        pins = PostgresPins(source, "app", clock=lambda: START)
        assert await pins.admit(ANA, "11")
        assert await pinned(admin, SCHEMA, "app", ANA) == Pin("11", START, START)
        await pins.pin_roster({ANA: "11"})  # the same person: their times stay
        assert await pinned(admin, SCHEMA, "app", ANA) == Pin("11", START, START)
        await pins.pin_roster({ANA: "22"})
        assert await pinned(admin, SCHEMA, "app", ANA) == Pin("22", None, None)
        assert not await pins.admit(ANA, "11")
        assert await pins.admit(ANA, "22")

        # Only the id that is pinned releases it, and nobody but the owner can.
        assert not await release(admin, SCHEMA, "app", ANA, "11")
        with (
            psycopg.connect(pg_server.conninfo(LOGIN, database)) as db,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            db.execute(q(f"SET ROLE {SCHEMA}_runtime"))
            db.execute(q(f"DELETE FROM {SCHEMA}.identity_pins"))
        assert await release(admin, SCHEMA, "app", ANA, "22")
        assert await pinned(admin, SCHEMA, "app", ANA) is None
        assert await pins.admit(ANA, "11")
    finally:
        await source.aclose()


async def test_a_database_that_does_not_answer_is_never_an_answer() -> None:
    nowhere = "host=/nowhere dbname=x user=y"
    source = ConnectionSource(SourceSettings(nowhere, SCHEMA, acquire_timeout_s=0.2))
    try:
        with pytest.raises(StoreUnavailable):
            await PostgresPins(source, "app").admit(ANA, "11")
    finally:
        await source.aclose()
    with pytest.raises(StoreUnavailable):
        await pinned(nowhere, SCHEMA, "app", ANA)
