"""Workspace group claims on the Databricks host, with fakes only.

A group grants roles only to a person the roster already admits; the groups come from the
workspace's answer to the person's own token, never from a request header. Nothing here ran
against a workspace; `scripts/workspace_groups.py` is the run."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from batten.contracts import Actor, OperationCall
from batten.hosting.databricks import _deployment
from batten.hosting.databricks.__main__ import session
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks.identity import (
    DatabricksIdentities,
    TokenVerifier,
    Verified,
    WorkspaceMe,
)
from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres
from batten.umf_postgres.local.prepared import PreparedCommand
from starlette.requests import Request
from test_databricks_identity import PERSON, TOKEN, Log, app_for, call, headers
from test_databricks_jobs_deployment import USER, build, identities

GROUP = "777"
GRANTS = {"submit": frozenset({"member"}), "run": frozenset({"worker"})}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def admitted(tmp_path: Path, group_roles: object | None = None) -> Deployment:
    people: dict[str, object] = dict(identities(service=False))
    if group_roles is not None:
        people["groupRoles"] = group_roles
    archive, directory, approval = build(tmp_path, None, people)
    return load(directory, archive, approval)


@pytest.fixture
def deployment(tmp_path: Path) -> Deployment:
    found = admitted(tmp_path, [{"group": GROUP, "roles": ["worker"]}])
    return replace(found, grants=GRANTS)


class Workspace:
    """A fake workspace: the groups it currently says the person is in."""

    def __init__(self, groups: frozenset[str] | None) -> None:
        self.groups, self.calls = groups, 0

    def verifier(self) -> TokenVerifier:
        async def verify(token: str) -> Verified | None:
            self.calls += 1
            if token != TOKEN or self.groups is None:
                return None
            return "123", "person@example.org", self.groups

        return verify


async def enter(identity: DatabricksIdentities) -> bool:
    return await identity.verified(PERSON, TOKEN)


def test_the_environment_names_groups_by_id_and_only_declared_roles(
    tmp_path: Path,
) -> None:
    found = admitted(tmp_path, [{"group": GROUP, "roles": ["worker"]}])
    assert found.group_roles == {GROUP: frozenset({"worker"})}
    (tmp_path / "none").mkdir()
    assert admitted(tmp_path / "none").group_roles == {}
    for bad in (
        [{"group": GROUP, "roles": ["root"]}],  # undeclared role
        [{"group": GROUP, "roles": []}],
        [{"group": "admins", "roles": ["worker"]}],  # a name, not an id
        [{"group": GROUP, "roles": ["worker"]}] * 2,
        [{"group": GROUP, "roles": ["worker"], "extra": 1}],
        {"group": GROUP},
    ):
        (tmp_path / "bad").mkdir(exist_ok=True)
        with pytest.raises(ValueError):
            admitted(tmp_path / "bad", bad)


def test_group_roles_need_a_verifier(deployment: Deployment) -> None:
    with pytest.raises(ValueError, match="need token verification"):
        DatabricksIdentities(deployment)
    DatabricksIdentities(deployment, Workspace(frozenset()).verifier())


def test_a_job_deployment_with_group_roles_builds_identities_with_no_verifier(
    deployment: Deployment,
) -> None:
    """The batch job path (`_job.run_job`) has no verifier and `JobIdentity` never consults
    group roles, so it must not hit `test_group_roles_need_a_verifier`'s refusal."""
    assert deployment.group_roles  # the fixture declares some
    DatabricksIdentities(replace(deployment, group_roles={}))


async def test_a_group_grant_allows_and_removal_revokes_within_the_window(
    deployment: Deployment,
) -> None:
    now = [0.0]
    workspace = Workspace(frozenset({GROUP}))
    identity = DatabricksIdentities(
        deployment, workspace.verifier(), clock=lambda: now[0]
    )
    assert not await identity.check(PERSON, "run")  # nothing read yet: fail closed
    assert await enter(identity)
    assert await identity.check(PERSON, "run")
    assert await identity.check(PERSON, "submit")  # roster role kept
    workspace.groups = frozenset()  # removed from the group
    assert await enter(identity) and await identity.check(
        PERSON, "run"
    )  # within window
    now[0] = 61.0
    assert await enter(identity)
    assert not await identity.check(PERSON, "run")
    assert await identity.check(PERSON, "submit")


async def test_groups_not_mapped_grant_nothing(deployment: Deployment) -> None:
    identity = DatabricksIdentities(
        deployment, Workspace(frozenset({"1", "2"})).verifier()
    )
    assert await enter(identity)
    assert not await identity.check(PERSON, "run")


async def test_a_grant_lapses_when_the_window_does_even_without_a_new_request(
    deployment: Deployment,
) -> None:
    now = [0.0]
    identity = DatabricksIdentities(
        deployment, Workspace(frozenset({GROUP})).verifier(), clock=lambda: now[0]
    )
    assert await enter(identity) and await identity.check(PERSON, "run")
    now[0] = 61.0
    assert not await identity.check(PERSON, "run")


async def test_a_failed_group_read_refuses_and_drops_the_grant(
    deployment: Deployment,
) -> None:
    now = [0.0]
    workspace = Workspace(frozenset({GROUP}))
    identity = DatabricksIdentities(
        deployment, workspace.verifier(), clock=lambda: now[0]
    )
    assert await enter(identity) and await identity.check(PERSON, "run")
    workspace.groups = None  # the workspace cannot answer
    # Well within the original 60s window: an uncached token forces a fresh, failing
    # verification here, isolating that the drop is real and not just the window expiring.
    now[0] = 30.0
    assert not await identity.verified(PERSON, "a-different-uncached-token")
    assert not await identity.check(PERSON, "run")
    now[0] = 61.0
    assert not await enter(identity)
    assert not await identity.check(PERSON, "run")


async def test_another_persons_token_never_carries_groups_to_this_person(
    deployment: Deployment,
) -> None:
    async def other(token: str) -> Verified | None:
        return "555", "other@example.org", frozenset({GROUP})

    identity = DatabricksIdentities(deployment, other)
    assert not await identity.verified(PERSON, "tok-other")
    assert not await identity.check(PERSON, "run")


async def test_a_client_sent_group_header_is_ignored(deployment: Deployment) -> None:
    identity = DatabricksIdentities(deployment, Workspace(frozenset()).verifier())
    log = Log()
    app, _ = app_for(identity, log)
    claim = ((b"x-forwarded-groups", GROUP.encode()), (b"x-groups", GROUP.encode()))
    assert (await call(app, headers(extra=claim)))[0] == 200
    assert not await identity.check(PERSON, "run")
    assert await identity.check(PERSON, "submit")


async def test_the_last_verified_token_sets_the_persons_groups(
    deployment: Deployment,
) -> None:
    identity = DatabricksIdentities(
        deployment, Workspace(frozenset({GROUP})).verifier()
    )
    app, _ = app_for(identity, Log())
    assert (await call(app, headers()))[0] == 200
    assert await identity.check(PERSON, "run")
    assert not await identity.check(Actor(USER, session="999@456"), "run")


class Me(BaseHTTPRequestHandler):
    body: bytes = b""

    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, format: str, *args: object) -> None:
        return


async def read_me(body: object, limit: int = 65536) -> Verified | None:
    handler = type("Handler", (Me,), {"body": json.dumps(body).encode()})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        me = WorkspaceMe(f"127.0.0.1:{server.server_port}", scheme="http", limit=limit)
        return await me("tok")
    finally:
        server.shutdown()


async def test_the_workspace_reader_returns_direct_and_inherited_group_ids() -> None:
    me = {
        "id": "123",
        "userName": "person@example.org",
        "groups": [
            {"display": "a", "type": "direct", "value": "1"},
            {"display": "b", "type": "indirect", "value": "2"},
        ],
    }
    assert await read_me(me) == ("123", "person@example.org", frozenset({"1", "2"}))
    bare = {k: v for k, v in me.items() if k != "groups"}
    assert await read_me(bare) == ("123", "person@example.org", frozenset())


async def test_somebody_the_workspace_deactivated_is_never_verified() -> None:
    me = {"id": "123", "userName": "person@example.org", "groups": [{"value": "1"}]}
    assert await read_me({**me, "active": False}) is None
    assert await read_me({**me, "active": True}) == await read_me(me) is not None


async def test_a_malformed_group_list_is_a_failed_read() -> None:
    base = {"id": "123", "userName": "person@example.org"}
    for groups in ("admins", [{"display": "a"}], [{"value": 7}], [1], {"value": "1"}):
        assert await read_me({**base, "groups": groups}) is None
    assert (
        await read_me({**base, "groups": [{"value": "1"}] * 5000}, limit=1024) is None
    )


def hosted_worker(tmp_path: Path, people: Mapping[str, Mapping[str, Any]]) -> Any:
    model = (
        Path(__file__).resolve().parents[2]
        / "examples/time-tracker/time-tracker.umf.json"
    )
    (tmp_path / "w.mjs").write_text("// not run")
    (tmp_path / "a.json").write_text("{}")
    prepared = PreparedCommand(
        hashlib.sha256(b"fabricated prepared command").hexdigest(),
        {
            "physical": json.loads(model.read_text()),
            "seed": [],
            "targetTable": "entries",
            "operation": "submit",
            "operations": ["submit"],
            "records": [],
            "actors": [],
            "roles": [],
            "inputs": {},
            "failureCodes": [],
            "sql": "",
        },
    )
    return HostedWorkerPostgres(
        tmp_path / "w.mjs", tmp_path / "a.json", prepared, None, people
    )


async def test_the_worker_the_receipt_and_session_see_the_effective_roles(
    deployment: Deployment, tmp_path: Path
) -> None:
    """A role held only through a group reaches the hosted worker's identity input (which a
    `policy` authorization is decided on), the receipt identity and `/session`."""
    now = [0.0]
    workspace = Workspace(frozenset({GROUP}))
    identity = DatabricksIdentities(
        deployment, workspace.verifier(), clock=lambda: now[0]
    )
    worker = hosted_worker(tmp_path, identity.effective_people)
    call = OperationCall(operation="submit", inputs={}, actor=PERSON, key="k1")
    assert worker._identity_input(call)["identity"]["roles"] == [
        "member"
    ]  # not read yet
    assert await enter(identity)
    assert worker._identity_input(call)["identity"]["roles"] == ["member", "worker"]
    assert worker._receipt_identity(call) == [
        USER,
        "123@456",
        "business-key",
        ["member", "worker"],
    ]
    scope = {
        "type": "http",
        "state": {"actor": PERSON},
        "app": SimpleNamespace(state=SimpleNamespace(identities=identity)),
    }
    shown = json.loads(bytes((await session(Request(scope))).body))
    assert shown["actor"]["roles"] == ["member", "worker"]
    assert deployment.identities[USER]["roles"] == ["member"]  # the roster is untouched
    now[0] = 61.0  # the grant lapses with its window
    assert worker._identity_input(call)["identity"]["roles"] == ["member"]


async def test_a_slow_drip_response_is_cut_off_by_the_total_deadline() -> None:
    import time

    class Drip(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("content-length", "100000")
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                return

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        me = WorkspaceMe(
            f"127.0.0.1:{server.server_port}", scheme="http", timeout=2.0, deadline=0.6
        )
        started = time.monotonic()
        assert await me("tok") is None
        assert time.monotonic() - started < 3.0
    finally:
        server.shutdown()
