"""Multi-row actions, emit, lookup, selectors and the stage gate against Lakebase.

Skipped unless `scripts/workspace_actions.py --run` passes `--workspace-config`. Operator-run
only, with fabricated data, on the Databricks dev workspace."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.contracts import OperationCall, OperationOutcome
from batten.messaging import Limits
from batten.postgres import ConnectionSource, SourceSettings, migrate
from batten.postgres.messaging import COMPONENT as MESSAGING
from batten.postgres.messaging import PostgresMessageStore, StageTarget
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local._emit import requirements
from batten.umf_postgres.local.app_worker import MULTI_FORMAT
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
STORE = "batten_test_actions"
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
        "postgres",
        "generate-database-credential",
        CONFIG["endpoint"],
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


async def awake() -> str:
    """A DSN with a fresh credential once the (scale-to-zero) endpoint accepts connections."""
    for attempt in range(18):
        dsn = make_conninfo(conninfo(), password=await token())
        try:
            with psycopg.connect(dsn, connect_timeout=15):
                return dsn
        except psycopg.OperationalError:
            if attempt == 17:
                raise
            await asyncio.sleep(10)
    raise AssertionError("unreachable")


async def app(tmp_path: Path) -> ScriptedHosted:
    """The hosted worker over the stores outbox, as `--provision` leaves a deployment."""
    if "dsn" not in STATE:
        dsn = await awake()
        await migrate(conninfo(), STORE, [CONFIG["user"]], [MESSAGING], password=token)
        source = ConnectionSource(
            SourceSettings(conninfo(), STORE, max_size=2), password=token
        )
        await source.prepare([MESSAGING])
        STATE["source"] = source
        store = PostgresMessageStore(source, "release-1")
        await store.provision(list(requirements(CHANNELS).values()))
        with psycopg.connect(dsn, autocommit=True) as db:
            assert db.info.server_version // 10000 == 18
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
        STATE["dsn"] = dsn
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
        HostedConnection(STATE["dsn"]),
        people,
        StageTarget(STORE, "release-1"),
    )
    found.clock = lambda: NOW
    if "linked" not in STATE:
        found.link_outbox(STATE["dsn"])
        STATE["linked"] = True
    return found


async def run(worker: ScriptedHosted, one: OperationCall) -> OperationOutcome:
    """Invoke, retrying the same call while the scale-to-zero endpoint wakes: the worker's
    10 s connect timeout (three attempts) is `unavailable` with nothing started, so a retry is safe."""
    for _ in range(6):
        outcome = await worker.invoke(one)
        if (outcome.status, outcome.code) != ("unavailable", "provider_unconfirmed"):
            return outcome
        await asyncio.sleep(5)
    return outcome


def week(state: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(STATE["dsn"]) as db:
        return db.execute("SELECT id, state FROM app_data.week").fetchall()


async def test_a_multi_row_action_with_a_message_commits_and_the_consumer_reads_it(
    tmp_path: Path,
) -> None:
    worker = await app(tmp_path)
    worker.raw = reply(SUBMIT, [EMIT])
    done = await run(worker, call("k-ws-1"))
    assert done.status == "succeeded", done
    assert done.result["effects"] == 4
    (published,) = sent(done)
    wanted = next(iter(requirements(CHANNELS).values()))
    store = PostgresMessageStore(STATE["source"], "release-1")
    got = await store.receive(wanted, "audit", 5, 0, 5000, Limits())
    assert [d.message.message_id for d in got] == [published["message_id"]]
    assert week("") == [("w1", "submitted")]


async def test_replay_and_lookup_return_the_receipt_without_running(
    tmp_path: Path,
) -> None:
    worker = await app(tmp_path)
    worker.raw = reply(SUBMIT[:1])
    again = await run(worker, call("k-ws-1"))
    assert again.status == "succeeded", again
    assert again.result["status"] == "recovered"
    found = await run(worker, replace(call("k-ws-1"), phase="observe"))
    assert found.result["status"] == "recovered"
    gone = await run(worker, replace(call("k-ws-none"), phase="observe"))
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
    first = await run(worker, call("k-ws-2"))
    assert (first.status, first.code) == ("precondition_failed", "FOREIGN_KEY")
    again = await run(worker, call("k-ws-2"))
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
    done = await run(worker, call("k-ws-3"))
    assert done.result["step"] == {"matched": 1, "more": True, "last": "e1"}


async def test_the_stage_gate_refuses_an_ungranted_resource(tmp_path: Path) -> None:
    worker = await app(tmp_path)

    async def denied(resource: str) -> str:
        return "revoked"

    worker.stage_gate = denied
    worker.raw = reply(SUBMIT[:1], [EMIT])
    refused = await run(worker, call("k-ws-4"))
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
        run(one, call("k-ws-5")), run(two, call("k-ws-6"))
    )
    assert (first.status, second.status) == ("succeeded", "succeeded")
