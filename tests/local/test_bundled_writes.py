"""Overlapping writes to a bundled app's store, on native PostgreSQL (CONTRACT-015).

The store's writes take an advisory lock. Under SERIALIZABLE the transaction's snapshot is
taken at its first query, so the lock must be held before the transaction begins: a writer
that waited for the lock inside it would run on a snapshot from before the writer it
waited for, and be aborted with 40001. These tests run the worker's real statement order
with a stand-in for the Node evaluation (so no worker file is needed): each write reads
how many receipts exist, takes a moment, then records its own."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.contracts import Actor, OperationCall
from batten.umf_postgres.local.app_worker import AppWorkerPostgres
from batten.umf_postgres.local.prepared import PreparedCommand

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/time-tracker/time-tracker.umf.json"
ALEX = Actor("user:alex@example.org", "session-1")
KEY_A = "0000000000004000800000000000000a"
KEY_B = "0000000000004000800000000000000b"


def command() -> PreparedCommand:
    return PreparedCommand(
        hashlib.sha256(b"fabricated prepared command").hexdigest(),
        {
            "physical": json.loads(MODEL.read_text()),
            "seed": [],
            "targetTable": "entries",
            "operation": "submit",
            "operations": ["submit"],
            "records": [],
            "actors": [{"id": ALEX.subject, "roles": ["member"]}],
            "roles": ["member"],
            "inputs": {},
            "failureCodes": [],
            "sql": "",
        },
    )


class Counting(AppWorkerPostgres):
    """The real transaction and statement order, with the Node evaluation replaced."""

    seen: list[int]
    pause = 0.5

    def _evaluate(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        row = connection.execute(
            "SELECT count(*) FROM batten_guard.receipts"
        ).fetchone()
        assert row is not None
        self.seen.append(row[0])
        time.sleep(self.pause)
        return {"ok": True}, [{"kind": "none"}]

    def _apply(self, connection: psycopg.Connection[Any], effect: Any) -> None:
        return None


@pytest.fixture
async def worker(tmp_path: Path) -> Any:
    store = Counting(tmp_path / "store", command(), tmp_path / "w.mjs", tmp_path / "a")
    store.seen = []
    await store.initialize()
    await store.prepare()
    yield store
    await store.aclose()


def submit(key: str) -> OperationCall:
    return OperationCall("submit", {}, ALEX, key)


async def test_two_overlapping_writes_with_distinct_keys_both_commit(
    worker: Counting,
) -> None:
    started = asyncio.ensure_future(worker.invoke(submit(KEY_A)))
    await asyncio.sleep(0.15)
    second = asyncio.ensure_future(worker.invoke(submit(KEY_B)))
    first, later = await started, await second
    assert (first.status, later.status) == ("succeeded", "succeeded"), (first, later)
    # The second writer took its snapshot after the first committed: it saw that receipt.
    assert sorted(worker.seen) == [0, 1]


async def test_a_retry_of_a_key_in_flight_waits_and_replays_the_receipt(
    worker: Counting,
) -> None:
    started = asyncio.ensure_future(worker.invoke(submit(KEY_A)))
    await asyncio.sleep(0.15)
    retry = await worker.invoke(submit(KEY_A))
    first = await started
    assert first.status == "succeeded" and first.result["status"] == "applied"
    assert retry.status == "succeeded" and retry.result["status"] == "recovered"
    assert worker.seen == [0]  # the retry found the receipt and evaluated nothing


async def test_a_serialization_failure_is_a_certain_rollback_not_uncertain(
    worker: Counting, monkeypatch: pytest.MonkeyPatch
) -> None:
    def aborted(connection: psycopg.Connection[Any], call: OperationCall) -> Any:
        raise psycopg.errors.SerializationFailure("could not serialize access")

    monkeypatch.setattr(worker, "_write", aborted)
    result = await worker.invoke(submit(KEY_A))
    assert (result.status, result.code) == ("unavailable", "serialization_failure")
