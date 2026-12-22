"""What only the PostgreSQL invitation store must show: the runtime role cannot delete a row or
undo a revocation or a removal, and two instances never both take an invitation's last use. The
behaviour every store shares is in `tests/invitations`."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import psycopg
import pytest
from batten.invitations import (
    InvitationError,
    Join,
    Joined,
    Person,
    Request,
    RoleRule,
    Rules,
    Scope,
    plan,
)
from batten.postgres import ConnectionSource, SourceSettings, StoreUnavailable
from batten.postgres.audit import COMPONENT as AUDIT
from batten.postgres.audit import PostgresAudit
from batten.postgres.identity import COMPONENT
from batten.postgres.invitations import PostgresInvitations
from pgsupport import LOGIN, SCHEMA, PgServer, q

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
ROOM = Scope("room", "room-1")
HOST = Person("user:host@example.test", "1001", "host@example.test")
RULES = Rules(
    {"member": RoleRule(frozenset({"organizer"}), frozenset({"room"}), shareable=True)},
    timedelta(days=30),
    50,
)


def person(n: int) -> Person:
    return Person(f"user:p{n}@example.test", str(3000 + n), f"p{n}@example.test")


def shared(uses: int):
    return plan(
        RULES,
        HOST,
        frozenset({"organizer"}),
        Request("member", ROOM, timedelta(days=7), uses=uses),
        NOW,
    )


async def test_the_runtime_role_cannot_delete_or_undo(
    pg_server: PgServer, new_database
) -> None:
    database = new_database(True)
    source = ConnectionSource(
        SourceSettings(pg_server.conninfo(LOGIN, database), SCHEMA)
    )
    try:
        await source.prepare([COMPONENT])
        store = PostgresInvitations(source, "app")
        made = shared(2)
        await store.add(made.invitation)
        joined = await store.join(Join(made.token, person(1), NOW))
        await store.revoke(made.invitation.id, NOW + timedelta(hours=1))
        await store.remove(joined.admission.person_id, ROOM, NOW + timedelta(hours=1))
    finally:
        await source.aclose()
    refused = [
        "DELETE FROM {s}.invitations",
        "DELETE FROM {s}.invitation_admissions",
        "TRUNCATE {s}.invitation_admissions",
        "UPDATE {s}.invitations SET revoked_at = NULL",
        "UPDATE {s}.invitations SET revoked_at = now()",
        "UPDATE {s}.invitations SET use_limit = 50",
        "UPDATE {s}.invitation_admissions SET removed_at = NULL",
        "UPDATE {s}.invitation_admissions SET role = 'owner'",
        "UPDATE {s}.invitation_admissions SET person_id = 'invited:x'",
    ]
    for statement in refused:
        with psycopg.connect(pg_server.conninfo(LOGIN, database)) as db:
            db.execute(q(f"SET ROLE {SCHEMA}_runtime"))
            with pytest.raises((
                psycopg.errors.InsufficientPrivilege,
                psycopg.errors.RestrictViolation,
            )):
                db.execute(q(statement.format(s=SCHEMA)))


DEFAULTS = pytest.mark.parametrize(
    "isolation", [None, "repeatable read", "serializable"], ids=str
)


@pytest.fixture
async def instances(pg_server: PgServer, new_database):
    """Two instances of one application over separate pools, on a database whose default
    isolation level is `isolation`, or PostgreSQL's own default with None."""

    async def make(isolation: str | None) -> list[ConnectionSource]:
        database = new_database(True)
        if isolation is not None:
            pg_server.execute(
                q(
                    f"ALTER DATABASE {database} SET default_transaction_isolation"
                    f" = '{isolation}'"
                )
            )
        conninfo = pg_server.conninfo(LOGIN, database)
        with psycopg.connect(conninfo) as db:
            shown = db.execute(q("SHOW default_transaction_isolation")).fetchone()
            assert shown is not None and shown[0] == (isolation or "read committed")
        made = [
            ConnectionSource(SourceSettings(conninfo, SCHEMA, max_size=4))
            for _ in range(2)
        ]
        for source in made:
            await source.prepare([COMPONENT])
            opened.append(source)
        return made

    opened: list[ConnectionSource] = []
    yield make
    for source in opened:
        await source.aclose()


@DEFAULTS
async def test_two_instances_never_both_take_the_last_use(
    instances, isolation: str | None
) -> None:
    sources = await instances(isolation)
    stores = [PostgresInvitations(source, "app") for source in sources]
    for round in range(20):
        made = shared(1)
        await stores[0].add(made.invitation)
        people = [person(round * 10 + n) for n in range(6)]
        results = await asyncio.gather(
            *(
                stores[n % 2].join(Join(made.token, p, NOW))
                for n, p in enumerate(people)
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(r, Joined) for r in results) == 1
        assert all(
            isinstance(r, Joined)
            or (isinstance(r, InvitationError) and r.code == "invitation_used")
            for r in results
        )


@DEFAULTS
async def test_two_instances_never_give_one_user_id_two_permanent_ids(
    instances, isolation: str | None
) -> None:
    sources = await instances(isolation)
    stores = [PostgresInvitations(source, "app") for source in sources]
    for round in range(20):
        first, second = shared(1), shared(1)
        await stores[0].add(first.invitation)
        await stores[0].add(second.invitation)
        who = person(1000 + round)
        a, b = await asyncio.gather(
            stores[0].join(Join(first.token, who, NOW)),
            stores[1].join(Join(second.token, who, NOW)),
        )
        assert a.new and b.new
        held = await stores[0].admissions(who.user_id)
        assert len(held) == 2
        assert len({h.person_id for h in held}) == 1


async def test_each_application_sees_only_its_own_rows(
    pg_server: PgServer, new_database
) -> None:
    source = ConnectionSource(
        SourceSettings(pg_server.conninfo(LOGIN, new_database(True)), SCHEMA)
    )
    try:
        await source.prepare([COMPONENT])
        one, two = (
            PostgresInvitations(source, "one"),
            PostgresInvitations(source, "two"),
        )
        made = shared(5)
        await one.add(made.invitation)
        assert await two.get(made.invitation.id) is None
        assert await two.listed(ROOM) == ()
        with pytest.raises(InvitationError) as error:
            await two.join(Join(made.token, person(1), NOW))
        assert error.value.code == "invitation_unknown"
        with pytest.raises(InvitationError):
            await two.revoke(made.invitation.id, NOW)
        joined = await one.join(Join(made.token, person(1), NOW))
        assert await two.admissions(person(1).user_id) == ()
        assert await two.remove(joined.admission.person_id, ROOM, NOW) == 0
        elsewhere = shared(5)
        await two.add(elsewhere.invitation)
        other = await two.join(Join(elsewhere.token, person(1), NOW))
        assert other.admission.person_id != joined.admission.person_id
        assert [a.invitation_id for a in await one.admissions(person(1).user_id)] == [
            made.invitation.id
        ]
        assert (await one.get(made.invitation.id)) == made.invitation
    finally:
        await source.aclose()


async def test_a_fresh_row_takes_only_its_stamp_and_only_a_value(
    pg_server: PgServer, new_database
) -> None:
    database = new_database(True)
    source = ConnectionSource(
        SourceSettings(pg_server.conninfo(LOGIN, database), SCHEMA)
    )
    try:
        await source.prepare([COMPONENT])
        store = PostgresInvitations(source, "app")
        made = shared(2)
        await store.add(made.invitation)
        await store.join(Join(made.token, person(1), NOW))
    finally:
        await source.aclose()
    refused = [
        "UPDATE {s}.invitations SET revoked_at = NULL",
        "UPDATE {s}.invitations SET use_limit = 50, revoked_at = now()",
        "UPDATE {s}.invitations SET expires_at = now() + interval '1 year'",
        "UPDATE {s}.invitation_admissions SET removed_at = NULL",
        "UPDATE {s}.invitation_admissions SET role = 'owner', removed_at = now()",
        "UPDATE {s}.invitation_admissions SET person_id = 'invited:x'",
    ]
    for statement in refused:
        with psycopg.connect(pg_server.conninfo(LOGIN, database)) as db:
            db.execute(q(f"SET ROLE {SCHEMA}_runtime"))
            with pytest.raises(psycopg.errors.RestrictViolation):
                db.execute(q(statement.format(s=SCHEMA)))
    with psycopg.connect(pg_server.conninfo(LOGIN, database)) as db:
        db.execute(q(f"SET ROLE {SCHEMA}_runtime"))
        db.execute(q(f"UPDATE {SCHEMA}.invitations SET revoked_at = now()"))
        db.execute(q(f"UPDATE {SCHEMA}.invitation_admissions SET removed_at = now()"))


@pytest.mark.parametrize("pool", [1, 3])
async def test_joins_recorded_in_the_audit_never_wait_for_a_second_connection(
    pg_server: PgServer, new_database, pool: int
) -> None:
    """More joins than connections, each writing its record to the audit table on the same
    source: every one is admitted and recorded, none waits on the pool it holds."""
    conninfo = pg_server.conninfo(LOGIN, new_database(True))
    settings = SourceSettings(conninfo, SCHEMA, max_size=pool, acquire_timeout_s=5.0)
    source = ConnectionSource(settings)
    try:
        await source.prepare([COMPONENT, AUDIT])
        store, audit = PostgresInvitations(source, "app"), PostgresAudit(source, "app")
        count = 4 * pool + 4
        made = shared(count)
        await store.add(made.invitation)

        async def record(joined: Joined) -> None:
            await audit.append({
                "actor": joined.admission.subject,
                "operation": "identity:admitted",
                "invocation": joined.admission.user_id,
                "status": f"ok person={joined.admission.person_id}",
                "mutation": True,
            })

        joins = [
            store.join(Join(made.token, person(n), NOW, recorded=record))
            for n in range(count)
        ]
        results = await asyncio.wait_for(asyncio.gather(*joins), timeout=30)
        assert all(r.new for r in results)

        async def rows(cur):
            await cur.execute(
                q(
                    f"SELECT count(*) FROM {SCHEMA}.audit_events WHERE application = 'app'"
                )
            )
            return (await cur.fetchone())[0]

        assert await source.run(rows) == count
    finally:
        await source.aclose()


async def audit_rows(source: ConnectionSource) -> int:
    async def work(cur):
        await cur.execute(q(f"SELECT count(*) FROM {SCHEMA}.audit_events"))
        return (await cur.fetchone())[0]

    return await source.run(work)


@pytest.fixture
async def sources(pg_server: PgServer, new_database):
    """Two sources over one database, as two components of one host could be."""
    conninfo = pg_server.conninfo(LOGIN, new_database(True))
    made = [ConnectionSource(SourceSettings(conninfo, SCHEMA)) for _ in range(2)]
    for source in made:
        await source.prepare([COMPONENT, AUDIT])
    yield made
    for source in made:
        await source.aclose()


async def test_a_record_that_swallows_a_database_error_keeps_no_join(sources) -> None:
    source = sources[0]
    store = PostgresInvitations(source, "app")
    made = shared(2)
    await store.add(made.invitation)

    async def failing(cur):
        await cur.execute(q("SELECT 1 / 0"))

    async def swallowed(joined: Joined) -> None:
        with pytest.raises(psycopg.Error):
            await source.run(failing)

    with pytest.raises(StoreUnavailable):
        await store.join(Join(made.token, person(1), NOW, recorded=swallowed))
    assert await store.admissions(person(1).user_id) == ()
    assert (await store.join(Join(made.token, person(1), NOW))).new


async def test_only_the_joins_own_source_shares_its_transaction(sources) -> None:
    mine, other = sources
    store = PostgresInvitations(mine, "app")
    made = shared(2)
    await store.add(made.invitation)
    frame = {
        "actor": "user:p1@example.test",
        "operation": "identity:admitted",
        "invocation": "i",
        "status": "ok",
        "mutation": True,
    }

    async def both(joined: Joined) -> None:
        await PostgresAudit(other, "app").append(frame)
        await PostgresAudit(mine, "app").append(frame)
        raise OSError("record refused")

    with pytest.raises(OSError):
        await store.join(Join(made.token, person(1), NOW, recorded=both))
    assert await audit_rows(other) == 1
    assert await store.admissions(person(1).user_id) == ()


async def test_sharing_ends_with_its_block(sources) -> None:
    source = sources[0]
    lent = object()
    with source.sharing(cast(Any, lent)):
        pass
    seen: list[object] = []

    async def work(cur):
        seen.append(cur)

    await source.run(work)
    assert seen and seen[0] is not lent
