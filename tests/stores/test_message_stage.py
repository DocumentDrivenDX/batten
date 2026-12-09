"""Staging messages in a caller-owned transaction: they commit or vanish with the business rows."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator

import psycopg
import pytest
from batten.messaging import (
    EncodedPayload,
    Limits,
    MessagingError,
    OutgoingMessage,
    Requirement,
)
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.messaging import (
    PostgresMessageStore,
    StageIssuer,
    StageLimits,
    lock_resources_sync,
    stage_sync,
)
from pgsupport import COMPONENTS, SCHEMA, PgServer, q
from psycopg import sql

pytestmark = pytest.mark.integration
QUEUE = Requirement(
    "jobs", "queue", ("work",), ("p",), frozenset({"publish"}), frozenset()
)
LIMITS = Limits()


def msg(mid: str, body: bytes = b"{}") -> OutgoingMessage:
    return OutgoingMessage(mid, EncodedPayload("p", body))


@pytest.fixture
async def store(store_database: str) -> AsyncIterator[PostgresMessageStore]:
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=3))
    await source.prepare(COMPONENTS)
    built = PostgresMessageStore(source, "app")
    await built.provision([QUEUE])
    yield built
    await source.aclose()


def count(pg_server: PgServer, store_database: str, table: str) -> int:
    name = store_database.split("dbname=")[-1].split()[0]
    with psycopg.connect(pg_server.conninfo("postgres", name), autocommit=True) as c:
        row = c.execute(q(f"SELECT count(*) FROM {SCHEMA}.{table}")).fetchone()
    assert row is not None
    return int(row[0])


def run(store, conninfo, work, *, commit=True):
    now = time.monotonic()
    with psycopg.connect(conninfo) as connection:
        # the action's own statements open the transaction and assume the runtime role
        connection.execute(
            sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(f"{SCHEMA}_runtime"))
        )
        tx = StageIssuer(store.stage_target).open(
            connection, actor="a", deadline=now + 20
        )
        lock_resources_sync(store.stage_target, tx, [QUEUE], now)
        work(connection, tx, now)
        if commit:
            connection.commit()
    return tx


def test_staged_messages_commit_with_the_transaction(store, store_database, pg_server):
    def work(connection, tx, now):
        for n in range(2):
            stage_sync(
                store.stage_target,
                tx,
                QUEUE,
                msg(f"m{n}"),
                LIMITS,
                StageLimits(),
                now,
                "p",
            )

    run(store, store_database, work)
    assert count(pg_server, store_database, "messaging_messages") == 2
    assert count(pg_server, store_database, "messaging_deliveries") == 2


def test_a_rollback_removes_staged_messages(store, store_database, pg_server):
    def work(connection, tx, now):
        stage_sync(
            store.stage_target, tx, QUEUE, msg("m"), LIMITS, StageLimits(), now, "p"
        )
        connection.rollback()

    run(store, store_database, work, commit=False)
    assert count(pg_server, store_database, "messaging_messages") == 0


def test_a_failed_stage_poisons_and_aborts_the_transaction(
    store, store_database, pg_server
):
    def work(connection, tx, now):
        stage_sync(
            store.stage_target, tx, QUEUE, msg("a"), LIMITS, StageLimits(), now, "p"
        )
        with pytest.raises(MessagingError) as refused:
            stage_sync(
                store.stage_target,
                tx,
                QUEUE,
                msg("b", b"x" * 10),
                Limits(max_payload_bytes=5),
                StageLimits(),
                now,
                "p",
            )
        assert refused.value.code == "limit_exceeded"
        with pytest.raises(MessagingError) as again:
            stage_sync(
                store.stage_target, tx, QUEUE, msg("c"), LIMITS, StageLimits(), now, "p"
            )
        assert again.value.code == "transaction_invalid"
        with pytest.raises(psycopg.errors.InFailedSqlTransaction):
            connection.execute("SELECT 1")

    run(store, store_database, work, commit=False)
    assert count(pg_server, store_database, "messaging_messages") == 0


def test_a_conflicting_id_in_one_transaction_is_refused(
    store, store_database, pg_server
):
    def work(connection, tx, now):
        stage_sync(
            store.stage_target,
            tx,
            QUEUE,
            msg("m", b"1"),
            LIMITS,
            StageLimits(),
            now,
            "p",
        )
        same = stage_sync(
            store.stage_target,
            tx,
            QUEUE,
            msg("m", b"1"),
            LIMITS,
            StageLimits(),
            now,
            "p",
        )
        assert same.message_id == "m"
        with pytest.raises(MessagingError) as refused:
            stage_sync(
                store.stage_target,
                tx,
                QUEUE,
                msg("m", b"2"),
                LIMITS,
                StageLimits(),
                now,
                "p",
            )
        assert refused.value.code == "id_conflict"

    run(store, store_database, work)  # COMMIT of an aborted transaction rolls back
    assert count(pg_server, store_database, "messaging_messages") == 0


def test_per_action_limits_refuse(store, store_database, pg_server):
    def work(connection, tx, now):
        stage_sync(
            store.stage_target,
            tx,
            QUEUE,
            msg("a"),
            LIMITS,
            StageLimits(1, 100),
            now,
            "p",
        )
        with pytest.raises(MessagingError) as refused:
            stage_sync(
                store.stage_target,
                tx,
                QUEUE,
                msg("b"),
                LIMITS,
                StageLimits(1, 100),
                now,
                "p",
            )
        assert refused.value.code == "limit_exceeded"

    run(store, store_database, work)  # COMMIT of an aborted transaction rolls back


async def test_a_publish_that_commits_during_the_action_conflicts_with_it(
    store, store_database, pg_server
):
    """SERIALIZABLE snapshot safety: the resource row bump turns a hidden publish into 40001."""
    now = time.monotonic()
    with psycopg.connect(store_database) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        connection.execute(
            sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(f"{SCHEMA}_runtime"))
        )
        connection.execute(
            sql.SQL("SELECT count(*) FROM {}.messaging_messages").format(
                sql.Identifier(SCHEMA)
            )
        )  # the snapshot is taken here, before the other publisher commits
        await store.publish(QUEUE, msg("hidden"), "p", LIMITS)
        tx = StageIssuer(store.stage_target).open(
            connection, actor="a", deadline=now + 20
        )
        with pytest.raises(psycopg.errors.SerializationFailure):
            lock_resources_sync(store.stage_target, tx, [QUEUE], now)
        assert tx.poisoned
