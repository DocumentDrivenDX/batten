"""Concurrent writers on the one database."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import OperationCall, OperationOutcome
from test_multirow import EMIT, NOW, SUBMIT, Scripted, call, outbox, reply, rows, worker

pytestmark = pytest.mark.integration


async def test_a_writer_that_waited_for_the_lock_is_not_aborted_by_ssi(
    database: str, tmp_path: Path
) -> None:
    """The lock is taken before the snapshot, so the second writer starts from the state the
    first committed: it neither fails with 40001 nor reports an unknown outcome."""
    one, two = (worker(tmp_path, database, multi=True) for _ in range(2))
    one.raw = reply(SUBMIT[:1])
    two.raw = reply([
        {"record": "week", "kind": "update", "key": "w1", "values": {"state": "x"}}
    ])
    first, second = await asyncio.gather(one.invoke(call("a")), two.invoke(call("b")))
    assert (first.status, second.status) == ("succeeded", "succeeded")
    assert rows(database, "week") in ([("w1", "x")], [("w1", "submitted")])


async def test_a_key_reused_after_its_receipt_expired_stages_fresh_messages(
    database: str, staged: Scripted
) -> None:
    """Receipts are kept for a day and messages for a week. A message id that repeated after
    the receipt was pruned would count as already staged and never be delivered."""
    staged.raw = reply(SUBMIT[:1], [EMIT])
    await staged.invoke(call("k1"))
    later = NOW + timedelta(days=2)
    staged.clock = lambda: later
    assert await staged.prune() == 1
    staged.raw = reply([], [EMIT])
    again = await staged.invoke(call("k1", issued_at="2026-01-17T12:00:00Z"))
    assert again.status == "succeeded"
    assert len(outbox(database)[0]) == 2


async def test_a_writer_that_cannot_get_the_lock_gives_up_with_nothing_started(
    database: str, tmp_path: Path
) -> None:
    import psycopg

    app = worker(tmp_path, database, multi=True)
    app.lock_wait_ms = 300
    app.raw = reply(SUBMIT[:1])
    with psycopg.connect(database, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(170086)")
        refused = await app.invoke(call("a"))
    assert (refused.status, refused.code) == ("unavailable", "backpressure")
    assert rows(database, "week") == [("w1", "open")]
    assert (await app.invoke(call("a"))).status == "succeeded"


async def test_a_connection_lost_at_commit_is_uncertain_and_the_same_key_settles_it(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend is killed after the action ran and before COMMIT is acknowledged. The caller
    cannot know the outcome (`uncertain`); a lookup finds no receipt, and a retry with the
    same key applies the action once."""
    import psycopg

    app = worker(tmp_path, database, multi=True)
    app.raw = reply(SUBMIT[:1])
    original = app._write

    def kill_before_commit(
        connection: psycopg.Connection[Any], call: OperationCall
    ) -> OperationOutcome:
        done = original(connection, call)
        with psycopg.connect(database, autocommit=True) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(%s)", (connection.info.backend_pid,)
            )
        return done

    monkeypatch.setattr(app, "_write", kill_before_commit)
    lost = await app.invoke(call("k9"))
    assert (lost.status, lost.code) == ("uncertain", "provider_unconfirmed")
    assert rows(database, "week") == [("w1", "open")]
    monkeypatch.setattr(app, "_write", original)
    asked = await app.invoke(replace(call("k9"), phase="observe"))
    assert (asked.status, asked.code) == ("not_found", "not_found")
    again = await app.invoke(call("k9"))
    assert (again.status, again.result["status"]) == ("succeeded", "applied")
    assert rows(database, "week") == [("w1", "submitted")]
