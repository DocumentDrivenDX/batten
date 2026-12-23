"""Every host refuses an action that declares no authorization, before the worker sees it.

One release: `bare` declares nothing, `roled` and `chores` each name a role and `judged` has a
policy only the worker can evaluate. A hook runs before the worker, so a caller who lacks the
role must be refused before the hook too."""

from __future__ import annotations

import json
import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from _ungated import cli_args
from batten.capabilities import Context, Hook, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._job import request_from, run_job
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import _prepared, _run
from batten.hosting.local._bundle import _archive_contents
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


class Hooks:
    """One hook for every action, which notes that it ran."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    async def __call__(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        self.ran.append(call.operation)
        return await proceed()

    def named(self) -> dict[str, Hook]:
        return {str(action["id"]): self for action in ACTIONS}


# `alex` holds `member` and `sam` holds `worker`: each is refused the other's action.
@pytest.mark.parametrize(
    ("actor", "operation", "status"),
    [
        ("alex", "bare", "denied"),
        ("alex", "roled", "succeeded"),
        ("alex", "chores", "denied"),
        ("alex", "judged", "succeeded"),
        ("sam", "roled", "denied"),
        ("sam", "chores", "succeeded"),
    ],
)
async def test_the_local_prepared_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    actor: str,
    operation: str,
    status: str,
) -> None:
    archive, _, _ = build(tmp_path, None, identities(service=False), None, ACTIONS)
    with archive.open("rb") as raw:
        artifact, command, _, extras, grants = _prepared(_archive_contents(raw))
    command.value["actors"] = [
        {"id": "alex", "name": "A", "roles": ["member"]},
        {"id": "sam", "name": "S", "roles": ["worker"]},
    ]
    worker, hooks = Worker(), Hooks()
    monkeypatch.setattr(_app_cli, "AppWorkerPostgres", lambda *_, **__: worker)
    args = cli_args(
        port=8999,
        init=False,
        readmit=False,
        operation=operation,
        actor=actor,
        inputs="{}",
        key=KEY,
        phase="invoke",
        issued_at=None,
        cursor=None,
        profile=None,
    )
    capsys.readouterr()
    await _run(
        args, artifact, command, tmp_path, tmp_path, extras, hooks.named(), grants
    )
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert hooks.ran == worker.ran == ([operation] if status == "succeeded" else [])


# The second release declares no grant at all.
@pytest.mark.parametrize("actions", [ACTIONS, ACTIONS[:1]], ids=["mixed", "none"])
def test_the_standalone_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    actions: tuple[dict[str, object], ...],
) -> None:
    archive, directory, approval = build(
        tmp_path, None, identities(service=False), None, actions
    )
    worker = Worker()

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Worker, Path]]:
        (tmp_path / "stage").mkdir()
        yield worker, tmp_path / "stage"

    monkeypatch.setattr(_serving, "stage", stage)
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
            for name in (*(action["id"] for action in actions), "snapshot")
        }
    allowed = [n for n in ("roled", "judged", "snapshot") if n in found]
    assert found == {n: "succeeded" if n in allowed else "denied" for n in found}
    assert worker.ran == allowed


async def test_a_job_function(tmp_path: Path) -> None:
    """The service principal holds `worker` only, so a member's action is refused."""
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
