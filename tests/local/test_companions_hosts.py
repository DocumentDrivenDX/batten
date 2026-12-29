"""Companions (SD-023) on the local host and the standalone Databricks host: the same
socket and the same subject, `companion:<id>`: a fixture identity locally, a principal there."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import httpx2 as httpx
import pytest
import uvicorn
from _stream import free_port
from _ungated import cli_args
from batten.asgi import LocalIdentities
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._documents import principals
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import _prepared, _run
from batten.hosting.local._bundle import _archive_contents
from batten.hosting.local._companions import Companion, CompanionListener
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_companions import (
    DECLARED,
    HOST,
    KEY,
    USER,
    Worker,
    _bundle,
    _deployment_for,
    _people,
)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


@pytest.fixture
def sockets() -> Generator[Path]:
    from test_companions import short_directory

    with short_directory() as root:
        yield root


async def test_the_local_host_serves_a_companion_as_its_fixture_identity(
    tmp_path: Path, sockets: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the local host the companion is the fixture identity `companion:<id>`, as a service
    actor, with that identity's roles: listed and the worker's passes; listed but a member's
    is refused; a worker's action the release does not list for it never reaches the worker."""
    archive = _bundle(tmp_path, DECLARED)
    with archive.open("rb") as raw:
        artifact, command, _, extras, grants = _prepared(_archive_contents(raw))
    command.value["actors"] = [
        {"id": "companion:helper", "name": "Helper", "roles": ["worker"]},
        {"id": "alex", "name": "A", "roles": ["member"]},
    ]
    worker = Worker()
    monkeypatch.setattr(_app_cli, "AppWorkerPostgres", lambda *_, **__: worker)
    found: dict[str, tuple[int, str]] = {}

    async def run(server: uvicorn.Server, listeners: list[CompanionListener]) -> None:
        app = server.config.app
        assert isinstance(app, Starlette)
        async with app.router.lifespan_context(app):
            (listener,) = listeners
            listener.open().close()
            token = listener.companion.token_file.read_text()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=listener), base_url="http://companion"
            ) as client:
                for name in ("chores", "roled", "bare"):
                    reply = await client.post(
                        f"/api/operations/{name}",
                        json={"inputs": {}, "key": KEY},
                        headers={"authorization": f"Bearer {token}"},
                    )
                    found[name] = (reply.status_code, reply.json()["status"])
            listener.close()

    monkeypatch.setattr(_app_cli, "serve_alongside", run)
    args = cli_args(
        port=free_port(),
        init=False,
        readmit=False,
        operation=None,
        actor=None,
        inputs="{}",
        key=None,
        phase="invoke",
        issued_at=None,
        cursor=None,
        profile=None,
        companion=[f"helper={sockets / 'helper.sock'}"],
    )
    await _run(args, artifact, command, tmp_path, tmp_path, extras, {}, grants)
    assert found == {
        "chores": (200, "succeeded"),
        "roled": (403, "denied"),
        "bare": (403, "denied"),
    }
    assert [(op, actor.subject, actor.kind) for op, actor in worker.calls] == [
        ("chores", "companion:helper", "service")
    ]


async def test_the_local_host_needs_a_fixture_identity_for_its_companion(
    tmp_path: Path, sockets: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _bundle(tmp_path, DECLARED)
    with archive.open("rb") as raw:
        artifact, command, _, extras, grants = _prepared(_archive_contents(raw))
    command.value["actors"] = [
        {"id": "alex", "name": "A", "roles": ["member"]},
        {"id": "helper", "name": "Helper", "roles": ["worker"]},
    ]
    monkeypatch.setattr(_app_cli, "AppWorkerPostgres", lambda *_, **__: Worker())
    args = cli_args(
        port=free_port(),
        init=False,
        readmit=False,
        operation=None,
        actor=None,
        profile=None,
        companion=[f"helper={sockets / 'helper.sock'}"],
    )
    with pytest.raises(ValueError, match="needs the fixture identity companion:helper"):
        await _run(args, artifact, command, tmp_path, tmp_path, extras, {}, grants)


def test_the_deployment_binds_a_declared_companion(
    tmp_path: Path, sockets: Path
) -> None:
    archive, directory, approval = _deployment_for(
        tmp_path, DECLARED, _people(sockets / "helper.sock")
    )
    deployment = load(directory, archive, approval)
    (companion,) = deployment.companions
    assert companion == Companion(
        "helper", frozenset({"chores", "roled"}), sockets / "helper.sock"
    )
    assert deployment.identities["companion:helper"] == {
        "id": "companion:helper",
        "key": "helper",
        "email": "",
        "name": "helper",
        "roles": ["worker"],
    }


def test_the_deployment_refuses_what_the_release_does_not_declare(
    tmp_path: Path, sockets: Path
) -> None:
    with pytest.raises(ValueError, match="declares no companion helper"):
        _deployment_for(tmp_path, {}, _people(sockets / "helper.sock"))


def test_a_bound_companion_needs_a_role(tmp_path: Path, sockets: Path) -> None:
    with pytest.raises(ValueError, match="no declared role"):
        _deployment_for(tmp_path, DECLARED, _people(sockets / "helper.sock", []))


def test_a_declared_companion_left_unbound_is_not_served(tmp_path: Path) -> None:
    archive, directory, approval = _deployment_for(tmp_path, DECLARED, _people(None))
    deployment = load(directory, archive, approval)
    assert deployment.companions == ()
    assert not any(p.startswith("companion:") for p in deployment.identities)


@contextmanager
def _staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: Worker
) -> Generator[None]:
    @contextmanager
    def stage(*_: object) -> Generator[tuple[Worker, Path]]:
        (tmp_path / "stage").mkdir()
        yield worker, tmp_path / "stage"

    monkeypatch.setattr(_serving, "stage", stage)
    yield


def test_the_standalone_host_serves_its_companion(
    tmp_path: Path, sockets: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, directory, approval = _deployment_for(
        tmp_path, DECLARED, _people(sockets / "helper.sock")
    )
    worker = Worker()
    with _staged(tmp_path, monkeypatch, worker):
        app = standalone.create_app(
            load(directory, archive, approval),
            "host=unused",
            f"https://{HOST}",
            tmp_path / "audit",
        )
    (listener,) = app.state.companions
    person = {
        "x-forwarded-email": "person@example.org",
        "x-forwarded-user": "123@456",
        "x-forwarded-host": HOST,
        "origin": f"https://{HOST}",
    }
    call = {"inputs": {}, "key": KEY}
    with TestClient(app, base_url=f"https://{HOST}", headers=person) as client:
        before = TestClient(listener).post(
            "/api/operations/chores",
            json=call,
            headers={"authorization": "Bearer none"},
        )
        listener.open().close()
        token = listener.companion.token_file.read_text()
        bearer = {"authorization": f"Bearer {token}"}
        companion = TestClient(listener, base_url="http://companion")
        found = {
            name: companion.post(f"/api/operations/{name}", json=call, headers=bearer)
            for name in ("chores", "roled", "bare")
        }
        forwarded = companion.post(
            "/api/operations/chores", json=call, headers={**bearer, **person}
        )
        public = client.post("/api/operations/roled", json=call)
        as_companion = client.post(
            "/api/operations/chores",
            json=call,
            headers={**bearer, "x-forwarded-email": "", "x-forwarded-user": ""},
        )
        listener.close()
    assert before.status_code == 401
    assert {n: (r.status_code, r.json()["status"]) for n, r in found.items()} == {
        "chores": (200, "succeeded"),
        "roled": (403, "denied"),
        "bare": (403, "denied"),
    }
    assert forwarded.status_code == 400
    assert public.json()["status"] == "succeeded"
    assert as_companion.status_code == 403
    assert [(op, a.subject, a.kind) for op, a in worker.calls] == [
        ("chores", "companion:helper", "service"),
        ("roled", USER, "person"),
    ]
    audit = tmp_path / "audit"
    written = "".join(
        p.read_text(errors="ignore") for p in audit.rglob("*") if p.is_file()
    )
    assert token not in written


def second_release(root: Path) -> Path:
    found = root / "other"
    found.mkdir()
    return found


def test_a_companion_is_not_answered_before_the_host_has_started(
    tmp_path: Path, sockets: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, directory, approval = _deployment_for(
        tmp_path, DECLARED, _people(sockets / "helper.sock")
    )
    worker = Worker()
    with _staged(tmp_path, monkeypatch, worker):
        app = standalone.create_app(
            load(directory, archive, approval),
            "host=unused",
            f"https://{HOST}",
            tmp_path / "audit",
        )
    (listener,) = app.state.companions
    listener.open().close()
    token = listener.companion.token_file.read_text()
    reply = TestClient(listener).post(
        "/api/operations/chores",
        json={"inputs": {}, "key": KEY},
        headers={"authorization": f"Bearer {token}"},
    )
    listener.close()
    assert (reply.status_code, reply.json()) == (503, {"status": "unavailable"})
    assert worker.calls == []


async def test_a_companion_beside_group_roles_is_admitted_for_its_start_only(
    tmp_path: Path, sockets: Path
) -> None:
    """Groups never decide about a companion: nobody is asked about it, and the worker sees no
    groups for it. Work that outlives a call may ask whether it is still admitted."""
    people = {
        **_people(sockets / "helper.sock"),
        "groupRoles": [{"group": "7", "roles": ["member"]}],
        "groupNames": [],
    }
    archive, directory, approval = _deployment_for(tmp_path, DECLARED, people)

    async def never(token: str) -> None:
        raise AssertionError("the workspace was asked about a companion")

    identities = DatabricksIdentities(load(directory, archive, approval), never, platform=APPS_PLATFORM)
    first = identities.companion_actor("helper")
    assert await identities.still_admitted(first)
    assert await identities.check(first, "chores")
    assert not await identities.check(first, "roled")
    assert not await identities.check(first, "bare")
    entry = identities.effective_people["companion:helper"]
    assert (entry["roles"], entry["attributes"]) == (["worker"], {"groups": []})
    unlisted = _deployment_for(
        second_release(tmp_path),
        {"companions": [{"id": "helper", "operations": ["roled"]}]},
        people,
    )
    other = DatabricksIdentities(load(unlisted[1], unlisted[0], unlisted[2]), never, platform=APPS_PLATFORM)
    assert not await other.check(other.companion_actor("helper"), "chores")
    second = identities.companion_actor("helper")
    assert not await identities.still_admitted(first)
    assert not await identities.check(first, "chores")
    assert await identities.still_admitted(second)
    assert not await identities.still_admitted(replace(second, kind="person"))


def test_a_companion_may_be_bound_where_only_groups_admit_people(
    sockets: Path,
) -> None:
    env = {
        "access": {"use": [], "manage": []},
        "identityBindings": [],
        "roles": [{"role": "worker", "principals": ["companion:helper"]}],
    }
    bound = [Companion("helper", frozenset({"chores"}), sockets / "helper.sock")]
    assert set(principals(env, {"worker"}, bound, admitting=True)) == {
        "companion:helper"
    }
    with pytest.raises(ValueError, match="explicit application users"):
        principals(env, {"worker"}, bound)


async def test_a_local_companion_is_still_admitted_until_revoked_or_replaced() -> None:
    identities = LocalIdentities(
        {"helper": {"profile": {}, "operations": ["chores", "roled"]}},
        max_sessions=1,
        ttl_seconds=60.0,
    )
    first = identities.companion("helper", frozenset({"chores"}))
    assert first is not None
    assert await identities.still_admitted(first)
    assert await identities.check(first, "chores")
    assert not await identities.check(first, "roled")
    second = identities.companion("helper", frozenset({"chores"}))
    assert second is not None
    assert not await identities.still_admitted(first)
    identities.revoke("helper")
    assert not await identities.still_admitted(second)
    assert not await identities.check(second, "chores")
