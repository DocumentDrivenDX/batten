"""Several row changes in one action transaction, on native PostgreSQL (integration tier)."""

from __future__ import annotations

import secrets
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
import pytest
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.umf_postgres.local import _emit
from batten.umf_postgres.local._effects import Reply, parse_reply
from batten.umf_postgres.local.app_worker import MULTI_FORMAT, AppWorkerPostgres
from batten.umf_postgres.local.prepared import PreparedCommand
from psycopg import sql
from psycopg.conninfo import make_conninfo

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("node") is None, reason="needs a Node executable"),
]

RECORDS = [
    {"id": "week", "key": "id", "fields": ["id", "state"]},
    {
        "id": "entry",
        "key": "id",
        "fields": ["id", "week", "locked"],
        "indexed": ["week"],
    },
]
SCHEMA: LiteralString = """
CREATE SCHEMA app_data;
CREATE TABLE app_data.week (id text PRIMARY KEY, state text NOT NULL);
CREATE TABLE app_data.entry (
  id text PRIMARY KEY,
  week text NOT NULL REFERENCES app_data.week DEFERRABLE INITIALLY DEFERRED,
  locked boolean NOT NULL DEFAULT false);
INSERT INTO app_data.week VALUES ('w1', 'open');
INSERT INTO app_data.entry VALUES ('e1', 'w1', false), ('e2', 'w1', false);
CREATE SCHEMA batten_guard;
CREATE TABLE batten_guard.receipts
  (key text PRIMARY KEY, binding text NOT NULL, code text, result jsonb,
   issued_at timestamptz);
CREATE TABLE batten_guard.receipt_horizon
  (id boolean PRIMARY KEY DEFAULT TRUE CHECK (id), horizon timestamptz NOT NULL);
INSERT INTO batten_guard.receipt_horizon VALUES (TRUE, 'epoch');
GRANT SELECT ON batten_guard.receipt_horizon TO batten_guard_runner;
GRANT USAGE ON SCHEMA app_data, batten_guard TO batten_guard_runner;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app_data TO batten_guard_runner;
GRANT SELECT, INSERT ON batten_guard.receipts TO batten_guard_runner;
"""


class Scripted(AppWorkerPostgres):
    """The real transaction and statements, with the worker's reply supplied by the test."""

    raw: dict[str, Any]
    runs = 0
    after_evaluate: Callable[[], None] | None = None  # runs while the action is open

    def _evaluate(self, connection: Any, call: OperationCall) -> Reply:
        self.runs += 1
        found = parse_reply(
            self.raw, self.records, multi=self.multi, channels=self.channels
        )
        if self.after_evaluate is not None:
            self.after_evaluate()
        return found


@pytest.fixture
def database(pg_server: Any) -> str:
    name = f"multirow_{secrets.token_hex(4)}"
    with psycopg.connect(pg_server.admin, autocommit=True) as admin:
        admin.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles"
            " WHERE rolname = 'batten_guard_runner') THEN"
            " CREATE ROLE batten_guard_runner NOLOGIN; END IF; END $$"
        )
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    uri = make_conninfo(pg_server.admin, dbname=name)
    with psycopg.connect(uri, autocommit=True) as db:
        db.execute(SCHEMA)
    return uri


CHANNELS = {
    "timesheet-events": {
        "resource": "timesheets",
        "mode": "topic",
        "subscriptions": ["audit", "billing"],
        "profile": "json",
    }
}


def worker(
    tmp_path: Path, uri: str, *, multi: bool, channels: bool = False
) -> Scripted:
    value = {
        "format": MULTI_FORMAT if multi else "umf.app.local-postgres/1",
        "records": RECORDS,
        "operations": ["submit"],
        "actors": [{"id": "ana", "key": "ana", "roles": []}],
        **({"channels": CHANNELS} if channels else {}),
    }
    found = Scripted(tmp_path, PreparedCommand("0" * 64, value), tmp_path, tmp_path)
    found._uri = uri
    found.clock = lambda: NOW
    return found


NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
ISSUED = "2026-01-15T12:00:00Z"


def call(key: str = "k1", issued_at: str = ISSUED) -> OperationCall:
    return OperationCall("submit", {}, Actor("ana"), key, issued_at=issued_at)


def reply(
    effects: list[dict[str, Any]],
    messages: list[Any] | None = None,
    *,
    multi: bool = True,
) -> dict[str, Any]:
    body: dict[str, Any] = {"outcome": {"ok": True, "week": "w1"}, "effects": effects}
    return {**body, "messages": messages or []} if multi else body


def rows(uri: str, table: str) -> list[tuple[Any, ...]]:
    query = sql.SQL("SELECT * FROM {} ORDER BY id").format(
        sql.Identifier("app_data", table)
    )
    with psycopg.connect(uri) as db:
        return db.execute(query).fetchall()


SUBMIT = [
    {"record": "week", "kind": "update", "key": "w1", "values": {"state": "submitted"}},
    {"record": "entry", "kind": "update", "key": "e1", "values": {"locked": True}},
    {"record": "entry", "kind": "update", "key": "e2", "values": {"locked": True}},
    {"record": "entry", "kind": "insert", "values": {"id": "e3", "week": "w1"}},
]


async def test_several_effects_commit_together_and_replay(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    app.raw = reply(SUBMIT)
    done = await app.invoke(call())
    assert (done.status, done.result["effects"], done.result["status"]) == (
        "succeeded",
        4,
        "applied",
    )
    assert rows(database, "week") == [("w1", "submitted")]
    assert rows(database, "entry") == [
        ("e1", "w1", True),
        ("e2", "w1", True),
        ("e3", "w1", False),
    ]
    again = await app.invoke(call())
    assert (again.status, again.result["effects"], again.result["status"]) == (
        "succeeded",
        4,
        "recovered",
    )
    assert app.runs == 1  # the replay did not run the worker
    changed = await app.invoke(
        OperationCall("submit", {"x": "1"}, Actor("ana"), "k1", issued_at=ISSUED)
    )
    assert changed.code == "invocation_conflict"


async def test_a_failing_effect_rolls_back_every_effect(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    missing = {"record": "entry", "kind": "delete", "key": "nope"}
    app.raw = reply([*SUBMIT[:2], missing])
    outcome = await app.invoke(call())
    assert (outcome.status, outcome.code) == ("unavailable", "effects_rejected")
    assert rows(database, "week") == [("w1", "open")]
    assert rows(database, "entry")[0] == ("e1", "w1", False)
    with psycopg.connect(database) as db:
        assert db.execute("SELECT count(*) FROM batten_guard.receipts").fetchone() == (
            0,
        )


async def test_deferred_foreign_keys_allow_any_order_and_still_reject(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    child_first = [
        {"record": "entry", "kind": "insert", "values": {"id": "e9", "week": "w2"}},
        {"record": "week", "kind": "insert", "values": {"id": "w2", "state": "open"}},
    ]
    app.raw = reply(child_first)
    assert (await app.invoke(call("k2"))).status == "succeeded"
    orphan = [
        {"record": "entry", "kind": "insert", "values": {"id": "e8", "week": "zz"}}
    ]
    app.raw = reply(orphan)
    outcome = await app.invoke(call("k3"))
    assert (outcome.status, outcome.code) == ("precondition_failed", "FOREIGN_KEY")
    assert [r[0] for r in rows(database, "entry")] == ["e1", "e2", "e9"]


async def test_messages_are_refused_until_the_host_stages_them(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    app.raw = reply(SUBMIT[:1], [{"resource": "events"}])
    assert (await app.invoke(call("k4"))).code == "effects_rejected"
    assert rows(database, "week") == [("w1", "open")]


async def test_profile_one_still_applies_one_effect_only(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=False)
    app.raw = reply(SUBMIT[:2], multi=False)
    assert (await app.invoke(call("k5"))).status == "uncertain"
    assert rows(database, "week") == [("w1", "open")]


EMIT = {
    "id": "week-submitted",
    "channel": "timesheet-events",
    "payload": {"type": "week.submitted", "week": "w1"},
}


def sent(outcome: OperationOutcome) -> list[dict[str, str]]:
    return cast(list[dict[str, str]], outcome.result["messages"])


def outbox(uri: str) -> tuple[list[str], int]:
    with psycopg.connect(uri) as db:
        ids = db.execute(
            "SELECT message_id FROM batten_messaging.messaging_messages"
        ).fetchall()
        deliveries = db.execute(
            "SELECT count(*) FROM batten_messaging.messaging_deliveries"
        ).fetchone()
    assert deliveries is not None
    return [row[0] for row in ids], deliveries[0]


@pytest.fixture
def staged(database: str, tmp_path: Path) -> Scripted:
    with psycopg.connect(database, autocommit=True) as db:
        _emit.install(db, CHANNELS)
        _emit.verify(db)
    return worker(tmp_path, database, multi=True, channels=True)


async def test_an_emitted_message_commits_with_the_rows_and_replays(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT[:1], [EMIT])
    done = await staged.invoke(call())
    assert done.status == "succeeded"
    (published,) = sent(done)
    assert published["channel"] == "timesheet-events"
    assert outbox(database) == ([published["message_id"]], 2)  # one per subscription
    again = await staged.invoke(call())
    assert sent(again) == [published] and staged.runs == 1
    assert outbox(database) == ([published["message_id"]], 2)


async def test_a_failing_effect_after_an_emit_rolls_back_the_outbox(
    database: str, staged: Scripted
) -> None:
    orphan = {
        "record": "entry",
        "kind": "insert",
        "values": {"id": "e9", "week": "nope"},
    }
    staged.raw = reply([SUBMIT[0], orphan], [EMIT])
    refused = await staged.invoke(call())
    assert (refused.status, refused.code) == ("precondition_failed", "FOREIGN_KEY")
    assert outbox(database) == ([], 0)
    assert rows(database, "week") == [("w1", "open")]


async def test_message_ids_come_from_the_key_not_the_worker(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT[:1], [EMIT])
    first = await staged.invoke(call("k1"))
    staged.raw = reply([], [{**EMIT, "id": "other"}])
    second = await staged.invoke(call("k2"))
    ids = {
        sent(first)[0]["message_id"],
        sent(second)[0]["message_id"],
    }
    assert len(ids) == 2
    assert (
        sent(first)[0]["message_id"]
        == _emit.message_ids("submit", "ana", "k1", NOW.isoformat(), 0)[0]
    )


async def test_an_undeclared_channel_or_a_chosen_id_is_refused(
    database: str, staged: Scripted
) -> None:
    for bad in (
        {**EMIT, "channel": "elsewhere"},
        {**EMIT, "message_id": "mine"},
        {**EMIT, "payload": {}},
    ):
        staged.raw = reply(SUBMIT[:1], [bad])
        refused = await staged.invoke(call("kx"))
        assert (refused.status, refused.code) == ("unavailable", "effects_rejected")
    assert outbox(database) == ([], 0)
    assert rows(database, "week") == [("w1", "open")]


async def test_a_command_without_channels_cannot_emit(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    app.raw = reply(SUBMIT[:1])
    app.raw["messages"] = [EMIT]
    refused = await app.invoke(call())
    assert (refused.status, refused.code) == ("unavailable", "effects_rejected")
    assert rows(database, "week") == [("w1", "open")]


def test_verify_refuses_an_outbox_that_is_not_paired(database: str) -> None:
    with psycopg.connect(database, autocommit=True) as db:
        _emit.install(db, CHANNELS)
        db.execute(
            "UPDATE batten_guard.messaging_installation SET messaging_nonce = 'other'"
        )
        with pytest.raises(ValueError, match="proved"):
            _emit.verify(db)


ORPHAN = {"record": "entry", "kind": "insert", "values": {"id": "e9", "week": "nope"}}


async def test_a_constraint_rejection_is_recorded_and_replays(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    app.raw = reply([SUBMIT[0], ORPHAN])
    first = await app.invoke(call())
    assert (first.status, first.code, first.result["status"]) == (
        "precondition_failed",
        "FOREIGN_KEY",
        "rejected",
    )
    assert first.result["phase"] == "constraint-check"
    assert rows(database, "week") == [("w1", "open")]
    with psycopg.connect(database) as db:  # the condition changes; the answer must not
        db.execute("INSERT INTO app_data.week VALUES ('nope', 'open')")
    app.raw = reply(SUBMIT[:1])
    again = await app.invoke(call())
    assert (again.status, again.code, again.result["status"]) == (
        "precondition_failed",
        "FOREIGN_KEY",
        "recovered",
    )
    assert app.runs == 1


async def test_an_immediate_violation_names_the_effect_index(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    duplicate = {
        "record": "entry",
        "kind": "insert",
        "values": {"id": "e1", "week": "w1"},
    }
    app.raw = reply([SUBMIT[0], duplicate])
    refused = await app.invoke(call())
    assert (refused.code, refused.result["index"], refused.result["phase"]) == (
        "DUPLICATE_KEY",
        1,
        "effect",
    )
    assert rows(database, "week") == [("w1", "open")]


async def test_issued_at_is_required_and_bounded(database: str, tmp_path: Path) -> None:
    app = worker(tmp_path, database, multi=True)
    app.raw = reply(SUBMIT[:1])
    for bad in (
        "",
        "2026-01-15 12:00:00",
        "2026-01-15T12:10:00Z",
    ):  # none, form, future
        refused = await app.invoke(call("kb", bad))
        assert (refused.status, refused.code) == ("invalid", "invalid")
    skewed = await app.invoke(call("ks", "2026-01-15T12:04:59Z"))
    assert skewed.status == "succeeded"
    assert rows(database, "week") == [("w1", "submitted")]


async def test_a_different_issued_at_conflicts_with_the_retained_key(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    app.raw = reply(SUBMIT[:1])
    assert (await app.invoke(call())).status == "succeeded"
    other = await app.invoke(call("k1", "2026-01-15T12:00:01Z"))
    assert other.code == "invocation_conflict"
    assert (await app.invoke(call())).result["status"] == "recovered"


async def test_pruning_advances_the_horizon_and_expiry_survives_a_clock_rewind(
    database: str, tmp_path: Path
) -> None:
    app = worker(tmp_path, database, multi=True)
    app.raw = reply(SUBMIT[:1])
    assert (await app.invoke(call())).status == "succeeded"
    app.clock = lambda: datetime(2026, 1, 17, 12, 0, tzinfo=UTC)
    assert await app.prune() == 1
    expired = await app.invoke(call())
    assert (expired.status, expired.code) == ("invalid", "receipt_expired")
    app.clock = lambda: datetime(2026, 1, 15, 12, 5, tzinfo=UTC)  # the clock runs back
    rewound = await app.invoke(call())
    assert rewound.code == "receipt_expired"
    assert app.runs == 1  # the worker never ran for the expired retry


async def test_a_per_action_message_cap_is_a_recorded_rejection(
    database: str, staged: Scripted
) -> None:
    staged.stage_limits = _emit.StageLimits(1, 1_048_576)
    second = {**EMIT, "id": "again", "payload": {"type": "week.reopened"}}
    staged.raw = reply(SUBMIT[:1], [EMIT, second])
    refused = await staged.invoke(call())
    assert (refused.status, refused.code) == ("precondition_failed", "MESSAGE_LIMIT")
    assert (refused.result["index"], refused.result["phase"]) == (2, "effect")
    assert outbox(database) == ([], 0)
    assert rows(database, "week") == [("w1", "open")]
    again = await staged.invoke(call())  # recorded: replays without running the worker
    assert (again.code, again.result["status"], staged.runs) == (
        "MESSAGE_LIMIT",
        "recovered",
        1,
    )


def test_a_channel_the_messaging_contract_refuses_is_refused_at_construction(
    tmp_path: Path,
) -> None:
    queue = {
        "resource": "jobs",
        "mode": "queue",
        "subscriptions": ["delivery"],
        "profile": "json",
    }
    value = {
        "format": MULTI_FORMAT,
        "records": RECORDS,
        "operations": ["submit"],
        "actors": [],
        "channels": {"jobs": queue},  # a queue has the one `work` subscription
    }
    with pytest.raises(ValueError, match="not a valid messaging requirement"):
        Scripted(tmp_path, PreparedCommand("0" * 64, value), tmp_path, tmp_path)
