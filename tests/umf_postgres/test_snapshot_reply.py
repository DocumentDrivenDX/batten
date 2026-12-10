"""A snapshot read carries no effects; the effect-count rules belong to writes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import Actor, OperationCall
from batten.umf_postgres.local import app_worker
from batten.umf_postgres.local.app_worker import AppWorkerPostgres
from test_multirow import SUBMIT, call, reply, rows, worker

pytestmark = pytest.mark.integration


def feed(monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]) -> None:
    """The real `_evaluate`, with the worker process answering `body`."""

    def fake(argv: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(argv, 0, json.dumps(body).encode(), b"")

    monkeypatch.setattr(app_worker, "run", fake)


def _plain(found: Any, database: str) -> AppWorkerPostgres:
    plain = AppWorkerPostgres(found.data, found.command, found.worker, found.source)
    plain._uri = database
    plain.clock = found.clock
    return plain


def snapshot() -> OperationCall:
    return OperationCall("snapshot", {}, Actor("ana"))


@pytest.mark.parametrize("multi", [False, True])
async def test_a_snapshot_without_effects_succeeds(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi: bool
) -> None:
    app = _plain(worker(tmp_path, database, multi=multi), database)
    feed(monkeypatch, reply([], multi=multi))
    outcome = await app.invoke(snapshot())
    assert outcome.status == "succeeded"


@pytest.mark.parametrize("multi", [False, True])
async def test_a_snapshot_that_writes_is_still_refused(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi: bool
) -> None:
    app = _plain(worker(tmp_path, database, multi=multi), database)
    feed(monkeypatch, reply(SUBMIT[:1], multi=multi))
    outcome = await app.invoke(snapshot())
    assert outcome.status == "unavailable"
    assert rows(database, "week") == [("w1", "open")]


async def test_a_profile_one_write_keeps_its_one_effect_rule(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _plain(worker(tmp_path, database, multi=False), database)
    feed(monkeypatch, reply([], multi=False))
    refused = await app.invoke(call("a"))
    assert refused.status != "succeeded"
    feed(monkeypatch, reply(SUBMIT[:1], multi=False))
    assert (await app.invoke(call("b"))).status == "succeeded"


async def test_a_profile_two_write_may_carry_no_effects(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _plain(worker(tmp_path, database, multi=True), database)
    feed(monkeypatch, reply([], multi=True))
    assert (await app.invoke(call("a"))).status == "succeeded"
