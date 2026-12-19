"""The groups a prepared worker sees for a person (SD-022 slice 1): `groupNames` in the approved
environment, `attributes.groups` in the worker's identity input and in the receipt identity.

Fabricated groups and a fake workspace only; nothing here ran against a workspace."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment, _stage
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks.identity import (
    DatabricksIdentities,
    TokenVerifier,
    Verified,
)
from batten.hosting.local._app_cli import run_bundled_app
from batten.hosting.local._bundle import _archive_contents
from batten.hosting.local._directory import actors_directory
from batten.hosting.local._release_entitlements import check_fixture_groups
from release_fixture import LOCAL_USER, release
from test_databricks_groups import hosted_worker, read_me
from test_databricks_identity import PERSON, TOKEN
from test_databricks_jobs_deployment import JOBS, SP, build, identities

EDITORS, OTHER = "777", "888"
LISTED = [{"group": EDITORS, "name": "editors"}]
NAMED = {EDITORS: "Editors", OTHER: "Finance team"}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def deploy(
    tmp_path: Path, names: object, *, jobs: object = None, service: bool = False
) -> Deployment:
    people: dict[str, object] = dict(identities(service=service))
    if names is not None:
        people["groupNames"] = names
    archive, directory, approval = build(tmp_path, jobs, people)
    return load(directory, archive, approval)


class Workspace:
    """A fake workspace: the groups, with their display names, it says the person is in."""

    def __init__(self, groups: dict[str, str] | None) -> None:
        self.groups, self.reads = groups, 0

    def verifier(self) -> TokenVerifier:
        async def verify(token: str) -> Verified | None:
            self.reads += 1
            if token != TOKEN or self.groups is None:
                return None
            return "123", "person@example.org", dict(self.groups)

        return verify


async def seen(
    tmp_path: Path, names: object, groups: dict[str, str]
) -> tuple[list[str], object]:
    """What the worker sees as `user.groups`, and the receipt identity, after one read."""
    identity = DatabricksIdentities(
        deploy(tmp_path, names), Workspace(groups).verifier()
    )
    assert await identity.verified(PERSON, TOKEN)
    worker = hosted_worker(tmp_path, identity.effective_people)
    call = OperationCall(operation="submit", inputs={}, actor=PERSON, key="k1")
    shown = worker._identity_input(call)["identity"]["attributes"]["groups"]
    return shown, worker._receipt_identity(call)


async def test_a_listed_group_also_passes_its_name_and_an_unlisted_one_its_id_alone(
    tmp_path: Path,
) -> None:
    shown, receipt = await seen(tmp_path, LISTED, NAMED)
    assert shown == [EDITORS, OTHER, "editors"]
    assert receipt == [
        "user:person@example.org",
        "123@456",
        "business-key",
        ["member"],
        shown,
    ]
    ids_alone, _ = await seen(tmp_path, [], NAMED)
    assert ids_alone == [EDITORS, OTHER]


async def test_the_workspace_form_passes_display_names_it_can_tell_from_an_id(
    tmp_path: Path,
) -> None:
    groups = {
        **NAMED,
        "901": "12345",  # all digits: it could be taken for an id
        "902": "two\nlines",
        "903": "x" * 257,
        "904": "",
    }
    shown, _ = await seen(tmp_path, "workspace", groups)
    assert shown == sorted([*groups, "Editors", "Finance team"])


async def test_without_group_names_the_worker_and_the_receipt_are_as_before(
    tmp_path: Path,
) -> None:
    identity = DatabricksIdentities(deploy(tmp_path, None), Workspace(NAMED).verifier())
    assert await identity.verified(PERSON, TOKEN)
    worker = hosted_worker(tmp_path, identity.effective_people)
    call = OperationCall(operation="submit", inputs={}, actor=PERSON, key="k1")
    assert "attributes" not in worker._identity_input(call)["identity"]
    assert len(worker._receipt_identity(call)) == 4


async def test_a_stored_id_matches_on_both_hosts(tmp_path: Path) -> None:
    """An application stores `GroupIdentity.id`. On Databricks that is the SCIM id, which the
    entitlements read and the worker sees; locally the id and the name are one value, which
    the directory gives and the worker sees as `attributes.groups`."""
    identity = DatabricksIdentities(
        deploy(tmp_path, LISTED), Workspace(NAMED).verifier()
    )
    assert await identity.verified(PERSON, TOKEN)
    stored = identity.groups(PERSON)
    assert stored is not None and stored == {EDITORS, OTHER}
    worker = hosted_worker(tmp_path, identity.effective_people)
    call = OperationCall(operation="submit", inputs={}, actor=PERSON, key="k1")
    assert stored <= set(
        worker._identity_input(call)["identity"]["attributes"]["groups"]
    )

    local, held = "user:alex@example.org", ["g-1"]
    actors: dict[str, dict[str, Any]] = {
        local: {
            "id": local,
            "name": "Alex",
            "roles": ["member"],
            "groups": held,
            "attributes": {"groups": held},
        }
    }
    check_fixture_groups(actors)
    directory = actors_directory(actors, ())
    page = await directory.backend.groups(Actor(local), 0, 10, user_id=local)
    assert [g.id for g in page.items] == held


class Receipts:
    """The worker's receipt table, as far as `_write` reads and writes it."""

    def __init__(self) -> None:
        self.kept: tuple[str, dict[str, Any]] | None = None

    def execute(self, *_: object) -> Receipts:
        return self

    def fetchone(self) -> tuple[str, dict[str, Any]] | None:
        return self.kept


async def test_a_retry_after_any_group_change_is_invocation_conflict(
    tmp_path: Path,
) -> None:
    """The receipt identity holds every group, so joining one that no rule names refuses a
    retry with the same key, and the first outcome cannot be looked up with it."""
    workspace = Workspace({EDITORS: "Editors"})
    now = [0.0]
    identity = DatabricksIdentities(
        deploy(tmp_path, LISTED), workspace.verifier(), clock=lambda: now[0]
    )
    worker = hosted_worker(tmp_path, identity.effective_people)
    receipts = Receipts()

    def commit(_: object, call: OperationCall, binding: str) -> OperationOutcome:
        receipts.kept = (binding, {"ok": True})
        return OperationOutcome("succeeded", call.key or "", {})

    worker._commit = commit
    call = OperationCall(operation="submit", inputs={}, actor=PERSON, key="k1")
    assert await identity.verified(PERSON, TOKEN)
    assert worker._write(receipts, call).status == "succeeded"
    again = worker._write(receipts, call)  # the same person and groups: recovered
    assert (again.status, again.result["status"]) == ("succeeded", "recovered")
    first = worker._scope(call)
    workspace.groups = {EDITORS: "Editors", OTHER: "Finance team"}
    now[0] = 61.0
    assert await identity.verified(PERSON, TOKEN)
    assert worker._write(receipts, call).code == "invocation_conflict"
    assert worker._scope(call) != first


async def test_a_failed_read_refuses_where_the_worker_sees_groups(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, LISTED)
    workspace = Workspace(None)
    identity = DatabricksIdentities(deployment, workspace.verifier())
    assert not await identity.verified(PERSON, TOKEN)
    assert not await identity.check(PERSON, "submit")

    async def no_groups(token: str) -> Verified | None:
        return "123", "person@example.org"  # verified, but no groups read

    unread = DatabricksIdentities(deployment, no_groups)
    assert await unread.verified(PERSON, TOKEN)
    assert not await unread.check(PERSON, "submit")
    (tmp_path / "plain").mkdir()
    plain = DatabricksIdentities(deploy(tmp_path / "plain", None), no_groups)
    assert await plain.verified(PERSON, TOKEN)
    assert await plain.check(PERSON, "submit")


def test_group_names_need_token_verification(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="group names need token verification"):
        DatabricksIdentities(deploy(tmp_path, "workspace"))


@pytest.mark.parametrize(
    "names",
    [
        "every",
        {"group": EDITORS, "name": "editors"},
        [{"group": EDITORS}],
        [{"group": EDITORS, "name": "editors", "extra": 1}],
        [{"group": "g-777", "name": "editors"}],
        [{"group": EDITORS, "name": "7editors"}],
        [{"group": EDITORS, "name": "Editors"}],
        [{"group": EDITORS, "name": "e" * 65}],
        [{"group": EDITORS, "name": "a"}, {"group": EDITORS, "name": "b"}],
        [{"group": EDITORS, "name": "a"}, {"group": OTHER, "name": "a"}],
    ],
)
def test_malformed_group_names_are_refused_at_start(
    tmp_path: Path, names: object
) -> None:
    with pytest.raises(ValueError, match="group name"):
        deploy(tmp_path, names)


def test_a_batch_actor_gets_an_empty_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job stages the worker with the roster, and reads nobody's groups."""
    deployment = deploy(tmp_path, LISTED, jobs=JOBS, service=True)
    given: list[Any] = []
    monkeypatch.setattr(_stage, "HostedWorkerPostgres", lambda *a, **_: given.extend(a))
    with _stage.stage(deployment, ""):
        pass
    worker = hosted_worker(tmp_path, given[4])
    call = OperationCall(
        operation="submit", inputs={}, actor=Actor(SP, kind="batch"), key="k"
    )
    assert worker._identity_input(call)["identity"]["attributes"] == {"groups": []}


def test_a_fixture_actor_whose_groups_disagree_is_refused() -> None:
    def actor(**declared: object) -> dict[str, dict[str, object]]:
        return {"user:alex@example.org": {"id": "user:alex@example.org", **declared}}

    check_fixture_groups(actor(groups=["g-1"]))
    check_fixture_groups(actor(attributes={"groups": ["g-2"]}))
    check_fixture_groups(
        actor(groups=["g-1", "g-2"], attributes={"groups": ["g-2", "g-1"]})
    )
    with pytest.raises(ValueError, match="differ"):
        check_fixture_groups(actor(groups=["g-1"], attributes={"groups": ["g-2"]}))


async def test_the_workspace_form_names_a_shared_display_name_once(
    tmp_path: Path,
) -> None:
    shown, _ = await seen(tmp_path, "workspace", {EDITORS: "Editors", OTHER: "Editors"})
    assert shown == [EDITORS, OTHER, "Editors"]


async def test_more_than_a_thousand_groups_is_a_failed_read() -> None:
    base = {"id": "123", "userName": "person@example.org"}
    listed = [{"value": str(n), "display": f"g{n}"} for n in range(1, 1002)]
    assert await read_me({**base, "groups": listed}) is None
    kept = await read_me({**base, "groups": listed[:1000]})
    assert kept is not None and len(kept) == 3 and len(kept[2]) == 1000


async def test_a_call_past_two_windows_reads_the_groups_again_without_group_roles(
    tmp_path: Path,
) -> None:
    """The worker needs the groups, so a long call or turn reads them again with the token
    it holds, as it does for a role a group grants."""
    deployment = deploy(tmp_path, LISTED)
    assert not deployment.group_roles
    workspace, now = Workspace(NAMED), [0.0]
    identity = DatabricksIdentities(
        deployment, workspace.verifier(), clock=lambda: now[0]
    )
    assert await identity.verified(PERSON, TOKEN)
    now[0] = 2 * 60.0 + 10  # past the read and the window after it
    with identity.vault.hold(PERSON, TOKEN):
        assert await identity.check(PERSON, "submit")
    assert workspace.reads == 2


async def test_the_local_host_refuses_a_release_whose_fixture_groups_disagree(
    tmp_path: Path,
) -> None:
    archive, _, _ = release(tmp_path)
    with archive.open("rb") as raw:
        files = _archive_contents(raw)
    prepared = json.loads(files["prepared.json"])
    actor = prepared["actors"][0]
    assert actor["groups"] == ["g-1"]
    actor["attributes"] = {"groups": ["g-2"]}
    files["prepared.json"] = json.dumps(prepared).encode()
    manifest = json.loads(files["manifest.json"])
    pinned = hashlib.sha256(files["prepared.json"]).hexdigest()
    manifest["prepared"]["prepared.json"] = pinned
    files["manifest.json"] = json.dumps(manifest).encode()
    args = argparse.Namespace(
        data=tmp_path / "data",
        port=8999,
        init=False,
        readmit=False,
        prepared=None,
        prepared_sha256=None,
        allow_ungated_network=False,
        operation="rename",
        actor=LOCAL_USER,
    )
    with pytest.raises(ValueError, match="attributes.groups differ"):
        await run_bundled_app(args, files)
