"""Workspace group claims on the Databricks host, with fakes only.

A group grants roles only to a person the roster already admits; the groups come from the
workspace's answer to the person's own token, never from a request header. Nothing here ran
against a workspace; `scripts/workspace_groups_run.py` is the run."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from batten.contracts import Actor
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks.identity import (
    DatabricksIdentities,
    TokenVerifier,
    Verified,
    WorkspaceMe,
)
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


async def test_the_gate_applies_the_groups_of_the_request_token(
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


async def test_a_malformed_group_list_is_a_failed_read() -> None:
    base = {"id": "123", "userName": "person@example.org"}
    for groups in ("admins", [{"display": "a"}], [{"value": 7}], [1], {"value": "1"}):
        assert await read_me({**base, "groups": groups}) is None
    assert (
        await read_me({**base, "groups": [{"value": "1"}] * 5000}, limit=1024) is None
    )
