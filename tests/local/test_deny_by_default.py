from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from _release import EVERYONE, MATERIAL, without_tables
from batten.capabilities import Context, Hook, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._job import request_from, run_job
from batten.permissions import PermissionsError
from starlette.testclient import TestClient
from test_databricks_capabilities import DurableStore, approve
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
        "id": "chores",
        "authorization": {"kind": "roles", "profile": "p", "roles": ["worker"]},
    },
    {
        "id": "judged",
        "authorization": EVERYONE,
    },
)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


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


class Hooks:
    def __init__(self) -> None:
        self.ran: list[str] = []

    async def __call__(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        self.ran.append(call.operation)
        return await proceed()

    def named(self) -> dict[str, Hook]:
        return {str(action["id"]): self for action in ACTIONS}


def test_the_standalone_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    archive, directory, approval = build(
        tmp_path, None, identities(service=False), None, ACTIONS
    )
    worker = Worker()

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Worker, Path]]:
        (tmp_path / "stage").mkdir()
        yield worker, tmp_path / "stage"

    without_tables(monkeypatch, _serving, stage)
    with caplog.at_level(logging.WARNING, "batten.hosting"):
        app = standalone.create_app(
            load(directory, archive, approval),
            "host=unused",
            f"https://{HOST}",
            tmp_path / "audit",
            host_material=MATERIAL,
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
            for name in (action["id"] for action in ACTIONS)
        }
    allowed = [n for n in ("roled", "judged") if n in found]
    assert found == {n: "succeeded" if n in allowed else "denied" for n in found}
    assert worker.ran == allowed


async def test_a_job_function(tmp_path: Path) -> None:
    names = ("bare", "roled", "chores", "judged")
    jobs = {
        "prefix": JOBS["prefix"],
        "resource": JOBS["resource"],
        "jobs": [{"id": f"run-{name}", "function": name} for name in names],
    }
    archive, directory, approval = build(tmp_path, jobs, identities(), None, ACTIONS)
    deployment = replace(load(directory, archive, approval), hooks=names)
    worker, hooks = Worker(), Hooks()
    store = DurableStore()
    bindings = DatabricksBindings(
        store, hooks=hooks.named(), jobs_api=object(), jobs_task=lambda *_: {}
    )
    request = request_from("bare", "{}", "", "1", "")
    with pytest.raises(PermissionsError, match="permission_pending"):
        await run_job(deployment, worker, Log(), request, bindings)
    await approve(store, deployment)
    found = {
        name: (
            await run_job(
                deployment,
                worker,
                Log(),
                request_from(name, "{}", "", "1", ""),
                bindings,
            )
        ).status
        for name in names
    }
    assert found == {
        "bare": "denied",
        "roled": "denied",
        "chores": "succeeded",
        "judged": "succeeded",
    }
    assert hooks.ran == worker.ran == ["chores", "judged"]


def test_preparation_names_the_actions_that_will_be_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build(tmp_path, None, identities(service=False), None, ACTIONS)
    assert NOTICE in capsys.readouterr().err
    build(tmp_path, None, identities(service=False), None, ACTIONS[1:])
    assert capsys.readouterr().err == ""
