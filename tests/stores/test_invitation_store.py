"""What only the PostgreSQL invitation store must show: the runtime role cannot delete a row or
undo a revocation or a removal, and two instances never both take an invitation's last use. The
behaviour every store shares is in `tests/invitations`."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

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
from batten.postgres import ConnectionSource, SourceSettings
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


async def test_two_instances_never_both_take_the_last_use(
    pg_server: PgServer, new_database
) -> None:
    conninfo = pg_server.conninfo(LOGIN, new_database(True))
    sources = [
        ConnectionSource(SourceSettings(conninfo, SCHEMA, max_size=4)) for _ in range(2)
    ]
    try:
        for source in sources:
            await source.prepare([COMPONENT])
        stores = [PostgresInvitations(source, "app") for source in sources]
        for round in range(5):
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
    finally:
        for source in sources:
            await source.aclose()
