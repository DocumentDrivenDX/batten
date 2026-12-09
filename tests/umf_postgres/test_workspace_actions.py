"""Multi-row actions, emit, lookup, selectors and the stage gate against Lakebase.

Skipped unless `scripts/workspace_actions.py --run` passes `--workspace-config`. Operator-run
only, with fabricated data, on the Databricks dev workspace."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.messaging import Delivery
from batten.umf_postgres.local import _emit
from batten.umf_postgres.local.app_worker import MULTI_FORMAT
from batten.umf_postgres.local.consumer import OutboxConsumer
from batten.umf_postgres.local.prepared import PreparedCommand
from psycopg import sql
from psycopg.conninfo import make_conninfo
from test_hosted_outbox import ScriptedHosted
from test_multirow import (
    CHANNELS,
    EMIT,
    NOW,
    RECORDS,
    SCHEMA,
    SUBMIT,
    call,
    reply,
    sent,
)

pytestmark = pytest.mark.workspace
CONFIG: dict[str, str] = {}
STATE: dict[str, Any] = {}


@pytest.fixture(autouse=True)
def configured(request: pytest.FixtureRequest) -> None:
    path = request.config.getoption("--workspace-config")
    if not path:
        pytest.skip("workspace run only")
    CONFIG.update(json.loads(Path(path).read_text()))


async def token() -> str:
    process = await asyncio.create_subprocess_exec(
        "databricks",
        "--profile",
        CONFIG["profile"],
        "-o",
        "json",
        "database",
        "generate-database-credential",
        "--json",
        json.dumps({
            "request_id": os.urandom(8).hex(),
            "instance_names": [CONFIG["instance"]],
        }),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await process.communicate()
    if process.returncode:
        raise RuntimeError("credential unavailable")
    value: str = json.loads(out)["token"]
    return value


def conninfo() -> str:
    return make_conninfo(
        host=CONFIG["host"],
        port=5432,
        dbname=CONFIG["database"],
        user=CONFIG["user"],
        sslmode="verify-full",
        sslrootcert="system",
        **({"hostaddr": CONFIG["hostaddr"]} if "hostaddr" in CONFIG else {}),
    )


async def app(tmp_path: Path) -> ScriptedHosted:
    """The hosted worker over a database that this run installed, once.

    The outbox is installed the way the local host does (`_emit.install`), because this
    workspace's Lakebase is PostgreSQL 16 and the stores migration requires 18."""
    if "dsn" not in STATE:
        STATE["dsn"] = make_conninfo(conninfo(), password=await token())
        with psycopg.connect(STATE["dsn"], autocommit=True) as db:
            STATE["version"] = db.info.server_version // 10000
            db.execute(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles"
                " WHERE rolname = 'batten_guard_runner') THEN"
                " CREATE ROLE batten_guard_runner NOLOGIN; END IF; END $$"
            )
            db.execute(
                sql.SQL(
                    "GRANT batten_guard_runner TO {} WITH INHERIT FALSE, SET TRUE"
                ).format(sql.Identifier(CONFIG["user"]))
            )
            db.execute(SCHEMA)
            _emit.install(db, CHANNELS)
        print("server major version:", STATE["version"])
    value = {
        "format": MULTI_FORMAT,
        "records": RECORDS,
        "operations": ["submit"],
        "actors": [],
        "channels": CHANNELS,
    }
    people = {"ana": {"id": "ana", "key": "ana", "roles": []}}
    found = ScriptedHosted(
        tmp_path / "w.mjs",
        tmp_path / "s.json",
        PreparedCommand("0" * 64, value),
        STATE["dsn"],
        people,
        _emit.TARGET,
    )
    found.clock = lambda: NOW
    return found


def week(state: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(STATE["dsn"]) as db:
        return db.execute("SELECT id, state FROM app_data.week").fetchall()


async def test_a_multi_row_action_with_a_message_commits_and_the_consumer_reads_it(
    tmp_path: Path,
) -> None:
    worker = await app(tmp_path)
    worker.raw = reply(SUBMIT, [EMIT])
    done = await worker.invoke(call("k-ws-1"))
    assert (done.status, done.result["effects"]) == ("succeeded", 4)
    (published,) = sent(done)
    seen: list[str] = []

    async def handle(resource: str, subscription: str, delivery: Delivery) -> None:
        seen.append(delivery.message.message_id)

    consumer = OutboxConsumer(STATE["dsn"], CHANNELS, handle)
    assert await consumer.drain() == 2  # audit and billing
    await consumer.aclose()
    assert seen == [published["message_id"]] * 2
    assert week("") == [("w1", "submitted")]


async def test_replay_and_lookup_return_the_receipt_without_running(
    tmp_path: Path,
) -> None:
    worker = await app(tmp_path)
    worker.raw = reply(SUBMIT[:1])
    again = await worker.invoke(call("k-ws-1"))
    assert (again.status, again.result["status"]) == ("succeeded", "recovered")
    found = await worker.invoke(replace(call("k-ws-1"), phase="observe"))
    assert found.result["status"] == "recovered"
    gone = await worker.invoke(replace(call("k-ws-none"), phase="observe"))
    assert (gone.status, gone.code) == ("not_found", "not_found")
    assert worker.runs == 0


async def test_a_foreign_key_rejection_is_recorded_and_replays(tmp_path: Path) -> None:
    worker = await app(tmp_path)
    orphan = {
        "record": "entry",
        "kind": "insert",
        "values": {"id": "x1", "week": "nope"},
    }
    worker.raw = reply([orphan])
    first = await worker.invoke(call("k-ws-2"))
    assert (first.status, first.code) == ("precondition_failed", "FOREIGN_KEY")
    again = await worker.invoke(call("k-ws-2"))
    assert (again.code, again.result["status"]) == ("FOREIGN_KEY", "recovered")


async def test_a_selector_effect_steps_a_page(tmp_path: Path) -> None:
    worker = await app(tmp_path)
    page = {
        "id": "lock",
        "record": "entry",
        "kind": "set",
        "where": {"eq": ["week", "w1"]},
        "limit": 1,
        "on_limit": "step",
        "values": {"locked": True},
    }
    worker.raw = reply([page])
    done = await worker.invoke(call("k-ws-3"))
    assert done.result["step"] == {"matched": 1, "more": True, "last": "e1"}


async def test_the_stage_gate_refuses_an_ungranted_resource(tmp_path: Path) -> None:
    worker = await app(tmp_path)

    async def denied(resource: str) -> str:
        return "revoked"

    worker.stage_gate = denied
    worker.raw = reply(SUBMIT[:1], [EMIT])
    refused = await worker.invoke(call("k-ws-4"))
    assert (refused.status, refused.code) == ("denied", "permission_revoked")


async def test_two_writers_both_commit_on_lakebase(tmp_path: Path) -> None:
    one, two = await app(tmp_path), await app(tmp_path)
    for index, found in enumerate((one, two)):
        found.raw = reply([
            {
                "record": "week",
                "kind": "update",
                "key": "w1",
                "values": {"state": f"s{index}"},
            }
        ])
    first, second = await asyncio.gather(
        one.invoke(call("k-ws-5")), two.invoke(call("k-ws-6"))
    )
    assert (first.status, second.status) == ("succeeded", "succeeded")
