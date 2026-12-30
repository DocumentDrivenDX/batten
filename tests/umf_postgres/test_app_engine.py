"""An app engine in the host's process (SD-050): one transaction, on the rows it was decided on."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

import psycopg
import pytest
from batten.contracts import Actor, OperationCall
from batten.umf_postgres.local.app_engine import (
    AppAnswer,
    AppCall,
    AppEnginePostgres,
)
from batten.umf_postgres.local.prepared import PreparedCommand
from psycopg import sql
from test_multirow import FORMAT, ISSUED, NOW, RECORDS, SUBMIT, rows
from test_multirow import database as database

pytestmark = pytest.mark.integration


class Engine:
    def __init__(self, decide: Callable[[AppCall], AppAnswer]) -> None:
        self.decide = decide
        self.calls: list[AppCall] = []

    def answer(self, call: AppCall) -> AppAnswer:
        self.calls.append(call)
        return self.decide(call)


def store(
    data: Path,
    uri: str,
    decide: Callable[[AppCall], AppAnswer],
    *,
    profile: str = FORMAT,
) -> tuple[AppEnginePostgres, Engine]:
    engine = Engine(decide)
    value = {
        "format": profile,
        "records": RECORDS,
        "operations": ["submit"],
        "actors": [{"id": "ana", "key": "p1", "name": "Ana", "roles": ["member"]}],
    }
    found = AppEnginePostgres(data, PreparedCommand("0" * 64, value), engine)
    found._uri = uri
    found.clock = lambda: NOW
    return found, engine


def call(key: str = "k1", **inputs: object) -> OperationCall:
    return OperationCall("submit", inputs, Actor("ana"), key, issued_at=ISSUED)


def receipts(uri: str) -> int:
    with psycopg.connect(uri) as db:
        found = db.execute("SELECT count(*) FROM batten_guard.receipts").fetchone()
    assert found is not None
    return found[0]


async def test_the_engine_is_given_the_person_the_inputs_the_rows_and_the_time(
    database: str, tmp_path: Path
) -> None:
    app, engine = store(tmp_path, database, lambda _: AppAnswer({"ok": True}))
    assert (await app.invoke(call(note="late"))).status == "succeeded"
    given = engine.calls[0]
    assert (given.operation, dict(given.inputs)) == ("submit", {"note": "late"})
    assert given.person == {
        "id": "ana",
        "key": "p1",
        "name": "Ana",
        "roles": ["member"],
    }
    assert given.records == {
        "week": [{"id": "w1", "state": "open"}],
        "entry": [
            {"id": "e1", "week": "w1", "locked": False},
            {"id": "e2", "week": "w1", "locked": False},
        ],
    }
    assert given.now == "2026-01-15T12:00:00+00:00"


async def test_several_changes_and_the_receipt_are_one_transaction(
    database: str, tmp_path: Path
) -> None:
    app, engine = store(
        tmp_path, database, lambda _: AppAnswer({"ok": True, "week": "w1"}, SUBMIT)
    )
    done = await app.invoke(call())
    assert (done.status, done.result["effects"]) == ("succeeded", 4)
    again = await app.invoke(call())
    assert (again.status, again.result["status"]) == ("succeeded", "recovered")
    assert len(engine.calls) == 1
    assert rows(database, "week") == [("w1", "submitted")]
    assert len(rows(database, "entry")) == 3
    other = await app.invoke(call(note="other"))
    assert other.code == "invocation_conflict"


async def test_a_change_that_cannot_be_made_undoes_the_ones_before_it(
    database: str, tmp_path: Path
) -> None:
    missing = {"record": "entry", "kind": "delete", "key": "nope"}
    app, _ = store(
        tmp_path, database, lambda _: AppAnswer({"ok": True}, [*SUBMIT[:2], missing])
    )
    outcome = await app.invoke(call())
    assert (outcome.status, outcome.code) == ("unavailable", "effects_rejected")
    assert rows(database, "week") == [("w1", "open")]
    assert receipts(database) == 0


async def test_a_refusal_is_recorded_and_changes_nothing(
    database: str, tmp_path: Path
) -> None:
    app, engine = store(
        tmp_path, database, lambda _: AppAnswer({"ok": False, "code": "WEEK_CLOSED"})
    )
    first, second = await app.invoke(call()), await app.invoke(call())
    assert (first.status, first.code) == ("precondition_failed", "WEEK_CLOSED")
    assert second.code == "WEEK_CLOSED"
    assert (len(engine.calls), receipts(database)) == (1, 1)
    assert rows(database, "week") == [("w1", "open")]


async def test_a_rule_holds_when_calls_arrive_together(
    database: str, tmp_path: Path
) -> None:
    def at_most_four(given: AppCall) -> AppAnswer:
        entries = given.records["entry"]
        if len(entries) >= 4:
            return AppAnswer({"ok": False, "code": "FULL"})
        values = {"id": given.inputs["id"], "week": "w1"}
        return AppAnswer(
            {"ok": True}, [{"record": "entry", "kind": "insert", "values": values}]
        )

    app, _ = store(tmp_path, database, at_most_four)
    outcomes = await asyncio.gather(
        *(app.invoke(call(f"k{n}", id=f"n{n}")) for n in range(8))
    )
    assert sorted(o.code or "" for o in outcomes) == ["", "", *["FULL"] * 6]
    assert len(rows(database, "entry")) == 4


async def test_an_engine_that_raises_changes_nothing_and_says_so_only_in_the_log(
    database: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_: AppCall) -> AppAnswer:
        raise TypeError("the salary of ana")

    app, _ = store(tmp_path, database, broken)
    outcome = await app.invoke(call())
    assert (outcome.status, outcome.code) == ("unavailable", "effects_rejected")
    assert "salary" not in repr(outcome)
    assert "the app engine failed on submit" in caplog.text
    assert receipts(database) == 0


@pytest.mark.parametrize(
    "effect",
    [
        {"record": "batten_guard.receipts", "kind": "delete", "key": "k"},
        {"record": "week", "kind": "update", "key": "w1", "values": {"owner": "x"}},
        {"record": "week", "kind": "truncate"},
    ],
)
async def test_an_engine_cannot_reach_past_the_declared_records(
    database: str, tmp_path: Path, effect: dict[str, Any]
) -> None:
    app, _ = store(tmp_path, database, lambda _: AppAnswer({"ok": True}, [effect]))
    outcome = await app.invoke(call())
    assert (outcome.status, outcome.code) == ("unavailable", "effects_rejected")
    assert rows(database, "week") == [("w1", "open")]


async def test_an_answer_that_is_not_json_or_too_large_is_refused(
    database: str, tmp_path: Path
) -> None:
    answers = [
        AppAnswer({"ok": True, "when": NOW}),
        AppAnswer({"ok": True, "text": "x" * (4 * 1024 * 1024)}),
    ]
    app, _ = store(tmp_path, database, lambda _: answers.pop(0))
    for key in ("a", "b"):
        assert (await app.invoke(call(key))).code == "effects_rejected"


async def test_a_read_returns_rows_and_may_not_write(
    database: str, tmp_path: Path
) -> None:
    effects: list[dict[str, Any]] = []
    app, _ = store(
        tmp_path,
        database,
        lambda given: AppAnswer(
            {"ok": True, "weeks": list(given.records["week"])}, effects
        ),
    )
    read = OperationCall("snapshot", {}, Actor("ana"))
    done = await app.invoke(read)
    assert done.result["weeks"] == [{"id": "w1", "state": "open"}]
    effects.append(SUBMIT[0])
    assert (await app.invoke(read)).status == "unavailable"
    assert rows(database, "week") == [("w1", "open")]


async def test_a_person_the_release_does_not_name_never_reaches_the_engine(
    database: str, tmp_path: Path
) -> None:
    app, engine = store(tmp_path, database, lambda _: AppAnswer({"ok": True}))
    outcome = await app.invoke(
        OperationCall("submit", {}, Actor("bo"), "k", issued_at=ISSUED)
    )
    assert (outcome.status, engine.calls) == ("denied", [])


async def test_times_reach_the_engine_in_utc_whatever_the_database_shows(
    database: str, tmp_path: Path
) -> None:
    with psycopg.connect(database, autocommit=True) as db:
        db.execute(
            "ALTER TABLE app_data.week ADD COLUMN sent timestamptz"
            " DEFAULT '2026-01-15T03:00:00Z'"
        )
        name = db.info.dbname
        db.execute(
            sql.SQL("ALTER DATABASE {} SET timezone = 'America/New_York'").format(
                sql.Identifier(name)
            )
        )
    app, engine = store(tmp_path, database, lambda _: AppAnswer({"ok": True}))
    await app.invoke(call())
    assert engine.calls[0].records["week"][0]["sent"] == "2026-01-15T03:00:00+00:00"


async def test_an_undeclared_channel_is_refused(database: str, tmp_path: Path) -> None:
    message = {"id": "m1", "channel": "timesheet-events", "payload": {"week": "w1"}}
    app, _ = store(
        tmp_path, database, lambda _: AppAnswer({"ok": True}, SUBMIT[:1], [message])
    )
    assert (await app.invoke(call())).code == "effects_rejected"
    assert rows(database, "week") == [("w1", "open")]


def test_a_release_of_another_format_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="needs a umf.app.postgres/1 release"):
        store(
            tmp_path,
            "",
            lambda _: AppAnswer({"ok": True}),
            profile="umf.app.local-postgres/2",
        )


async def test_an_engine_that_hangs_does_not_block_the_next_write(
    database: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    started, release = Event(), Event()

    def decide(given: AppCall) -> AppAnswer:
        if given.inputs.get("hang"):
            started.set()
            release.wait(30)
        return AppAnswer({"ok": True}, SUBMIT[:1])

    app, _ = store(tmp_path, database, decide)
    app.engine_ms = 300
    hung = asyncio.create_task(app.invoke(call("hung", hang=True)))
    try:
        assert await asyncio.to_thread(started.wait, 10)
        # Sent while the first call holds the write lock, and carried out while it still hangs.
        assert (await app.invoke(call("next"))).status == "succeeded"
        assert not hung.done()
        # PostgreSQL ends the transaction; a timer of this process writes the log line beside it.
        for _ in range(100):
            if "has not answered submit in 300 ms" in caplog.text:
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail("the overdue engine was not logged")
    finally:
        release.set()
    # Its late answer is not applied, and the caller can send it again.
    late = await hung
    assert (late.status, late.code) == ("unavailable", "provider_unconfirmed")
    assert receipts(database) == 1
    assert (await app.invoke(call("hung"))).status == "succeeded"
