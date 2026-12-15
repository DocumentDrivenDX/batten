"""Every host refuses an action that declares no authorization, before the worker sees it.

One release, three actions: `bare` declares nothing, `roled` names a role and `judged` has a
policy only the worker can evaluate."""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._job import request_from, run_job
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import _prepared, _run
from batten.hosting.local._bundle import _archive_contents
from starlette.testclient import TestClient
from test_databricks_jobs_deployment import JOBS, Log, build, identities

HOST = "app.example.cloud.databricks.com"
KEY = "0123456789abcdef0123456789abcdef"
NOTICE = "declare no authorization, so every call to them is refused: bare"
ACTIONS: tuple[dict[str, object], ...] = (
    {"id": "bare"},
    {
        "id": "roled",
        "authorization": {"kind": "roles", "profile": "p", "roles": ["member"]},
    },
    {
        "id": "judged",
        "authorization": {"kind": "policy", "profile": "p", "resources": []},
    },
)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


class Worker:
    def __init__(self) -> None:
        self.ran: list[str] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.ran.append(call.operation)
        return OperationOutcome("succeeded", call.key or "", {})

    async def aclose(self) -> None:
        return None


@pytest.mark.parametrize(
    ("operation", "status"),
    [("bare", "denied"), ("roled", "succeeded"), ("judged", "succeeded")],
)
async def test_the_local_prepared_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    operation: str,
    status: str,
) -> None:
    archive, _, _ = build(tmp_path, None, identities(service=False), None, ACTIONS)
    with archive.open("rb") as raw:
        artifact, command, _, extras, grants = _prepared(_archive_contents(raw))
    command.value["actors"] = [{"id": "alex", "name": "A", "roles": ["member"]}]
    worker = Worker()
    monkeypatch.setattr(_app_cli, "AppWorkerPostgres", lambda *_: worker)
    args = argparse.Namespace(
        port=8999,
        init=False,
        readmit=False,
        operation=operation,
        actor="alex",
        inputs="{}",
        key=KEY,
        phase="invoke",
        issued_at=None,
        cursor=None,
        profile=None,
    )
    capsys.readouterr()
    await _run(args, artifact, command, tmp_path, tmp_path, extras, {}, grants)
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert worker.ran == ([operation] if status == "succeeded" else [])


def test_the_standalone_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    archive, directory, approval = build(
        tmp_path, None, identities(service=False), None, ACTIONS
    )
    worker = Worker()

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Worker, Path]]:
        (tmp_path / "stage").mkdir()
        yield worker, tmp_path / "stage"

    monkeypatch.setattr(standalone, "stage", stage)
    with caplog.at_level(logging.WARNING, "batten.hosting"):
        app = standalone.create_app(
            load(directory, archive, approval),
            "host=unused",
            f"https://{HOST}",
            tmp_path / "audit",
        )
    assert NOTICE in caplog.text
    headers = {
        "x-forwarded-email": "person@example.org",
        "x-forwarded-user": "123@456",
        "x-forwarded-host": HOST,
        "origin": f"https://{HOST}",
    }
    with TestClient(app, base_url=f"https://{HOST}", headers=headers) as client:
        found = {
            name: client.post(
                f"/api/operations/{name}", json={"inputs": {}, "key": KEY}
            ).json()["status"]
            for name in ("bare", "roled", "judged", "snapshot")
        }
    assert found == {
        "bare": "denied",
        "roled": "succeeded",
        "judged": "succeeded",
        "snapshot": "succeeded",
    }
    assert worker.ran == ["roled", "judged", "snapshot"]


async def test_a_job_function(tmp_path: Path) -> None:
    names = ("bare", "roled", "judged")
    jobs = {
        "prefix": JOBS["prefix"],
        "resource": JOBS["resource"],
        "jobs": [{"id": f"run-{name}", "function": name} for name in names],
    }
    archive, directory, approval = build(tmp_path, jobs, identities(), None, ACTIONS)
    deployment, worker = load(directory, archive, approval), Worker()
    found = {
        name: (
            await run_job(
                deployment, worker, Log(), request_from(name, "{}", "", "1", "")
            )
        ).status
        for name in names
    }
    assert found == {"bare": "denied", "roled": "succeeded", "judged": "succeeded"}
    assert worker.ran == ["roled", "judged"]


def test_preparation_names_the_actions_that_will_be_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build(tmp_path, None, identities(service=False), None, ACTIONS)
    assert NOTICE in capsys.readouterr().err
    build(tmp_path, None, identities(service=False), None, ACTIONS[1:])
    assert capsys.readouterr().err == ""
