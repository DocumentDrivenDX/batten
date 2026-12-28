from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zipfile import ZipFile

import prepare_databricks_app
import pytest
from approval_desk.operations import DECLARED, ENTITLEMENTS, ApprovalOperations
from batten.contracts import Actor, Operation
from batten.hosting.databricks import _deployment
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._relational import DataBinding
from batten.hosting.databricks.embedded import DatabricksBindings
from batten.hosting.databricks.identity import DatabricksIdentities, TokenVerifier
from batten.hosting.local.artifacts import table_release, with_operations
from batten.testing import FakeWorkspace, embedded_host
from job_release import SP, SP_ID, with_jobs
from table_deployment import (
    ANA,
    AUTHORIZATION,
    BEN,
    ORIGIN,
    RESOURCE,
    SUBJECTS,
    bundle,
    roster,
    table_deployment,
)

DSN_SETTINGS = {"connection": "dsn"}
DSN = "host=db.test sslmode=verify-full"
MAY_CALL: dict[str, Sequence[str]] = {
    "list": ["member"],
    "get": ["member"],
    "locate": ["member"],
    "submit": ["member"],
    "decide": ["reviewer"],
}
RESOLVED_BY_A_CHANGE = {"id": "request", "resolve": "submit"}
STORES = {
    "schema": "batten_store",
    "components": ["audit", "permissions"],
    "sharesApplicationData": True,
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


Released = tuple[Deployment, Path, Path, str]


def released(folder: Path, **more: Any) -> Released:
    given: dict[str, Any] = {
        "operations": DECLARED,
        "may_call": MAY_CALL,
        "entitlements": ENTITLEMENTS,
        **more,
    }
    found, archive, approval = table_deployment(folder, authorization=None, **given)
    return found, folder, archive, approval


def deploy(folder: Path, **more: Any) -> Deployment:
    return released(folder, **more)[0]


def manifest(path: Path) -> dict[str, Any]:
    with ZipFile(path) as archive:
        return json.loads(archive.read("manifest.json"))


def declared(path: Path, *entries: object, **more: object) -> bytes:
    bundle(path, None)
    with ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    value = {**json.loads(files["manifest.json"]), "operations": list(entries), **more}
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(value))
        archive.writestr("application.umf.json", files["application.umf.json"])
    return path.read_bytes()


def entry(**more: object) -> dict[str, object]:
    return {"id": "list", "mutation": False, "roles": ["member"], **more}


async def test_the_release_declares_exactly_the_applications_operations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deployment = deploy(tmp_path)
    assert "refused: edit" in capsys.readouterr().err
    assert deployment.own_operations
    assert {o.id: o.mutation for o in deployment.operations} == {
        "list": False,
        "get": False,
        "locate": False,
        "submit": True,
        "edit": True,
        "decide": True,
    }
    people = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    ana, ben = (Actor(name, session=SUBJECTS[name]) for name in (ANA, BEN))
    assert await people.check(ana, "submit") and await people.check(ben, "decide")
    assert not await people.check(ana, "decide")
    for refused in ("edit", "list_requests", "decide_request", "snapshot"):
        assert not await people.check(ben, refused)
    assert await people.check(ana, "tables.decide_request")
    assert not await people.check(ana, "tables.unknown")
    assert not await people.check(Actor("system"), "tables.list_requests")


async def test_snapshot_is_only_a_name_without_a_worker(tmp_path: Path) -> None:
    operations = (*DECLARED, Operation("snapshot", False))
    given = {**MAY_CALL, "snapshot": ["reviewer"]}
    people = DatabricksIdentities(
        deploy(tmp_path, operations=operations, may_call=given), platform=APPS_PLATFORM
    )
    assert not await people.check(Actor(ANA, session=SUBJECTS[ANA]), "snapshot")
    assert await people.check(Actor(BEN, session=SUBJECTS[BEN]), "snapshot")


def test_the_manifest_carries_the_fields_of_an_operation(tmp_path: Path) -> None:
    raw = bundle(tmp_path / "app.bab", None).read_bytes()
    operation = Operation(
        "count", False, attributes=(("subject_id", "id"),), timeout_seconds=12.5
    )
    written = with_operations(raw, (operation,), {"count": {"reviewer", "member"}})
    assert with_operations(
        written, (operation,), {"count": ["member", "reviewer"]}
    ) == (written)
    (tmp_path / "app.bab").write_bytes(written)
    assert manifest(tmp_path / "app.bab")["operations"] == [
        {
            "id": "count",
            "mutation": False,
            "roles": ["member", "reviewer"],
            "timeout_seconds": 12.5,
            "attributes": {"subject_id": "id"},
        }
    ]
    found = table_release(written)
    assert found.own and found.operations == (operation,)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"roles": None}, "invalid action authorization"),
        ({"roles": "member"}, "invalid action authorization"),
        ({"mutation": "no"}, "not declared correctly"),
        ({"job": 1}, "not declared correctly"),
        ({"timeout_seconds": 0}, "not declared correctly"),
        ({"timeout_seconds": True}, "not declared correctly"),
        ({"timeout_seconds": None}, "not declared correctly"),
        ({"attributes": {"Bad Name": "id"}}, "attribute slots"),
        ({"surprise": 1}, "needs id, mutation and roles"),
        ({"id": "tables.list_requests"}, "a name of the table port"),
        ({"id": "a/b"}, "invalid bundle identifier"),
        ({"resource": {"kind": "request"}}, "invalid resources"),
        (
            {"resource": {"kind": "request", "input": "id", "action": "decide"}},
            "a resource without entitlements: list",
        ),
    ],
)
def test_an_unsound_operation_is_refused(
    tmp_path: Path, change: dict[str, object], message: str
) -> None:
    table_release(declared(tmp_path / "app.bab", entry()))
    with pytest.raises(ValueError, match=message):
        table_release(declared(tmp_path / "app.bab", entry(**change)))


def test_operations_and_authorization_exclude_each_other(tmp_path: Path) -> None:
    for given in (AUTHORIZATION, {}):
        with pytest.raises(ValueError, match="never both"):
            table_release(declared(tmp_path / "a.bab", entry(), authorization=given))
    with pytest.raises(ValueError, match="never both"):
        table_deployment(
            tmp_path / "b",
            operations=DECLARED,
            may_call=MAY_CALL,
            entitlements=ENTITLEMENTS,
        )
    with pytest.raises(ValueError, match="declared twice"):
        table_release(declared(tmp_path / "c.bab", entry(), entry()))


@pytest.mark.parametrize(
    ("more", "message"),
    [
        ({"may_call": {"erase": ["member"]}}, "not declared: erase"),
        ({"may_call": {"list": "member"}}, "needs a list of roles"),
        ({"may_call": None}, "go together"),
        ({"operations": None, "entitlements": None}, "go together"),
        (
            {"operations": None, "may_call": None},
            "need the application's own operations",
        ),
        ({"entitlements": None}, "without entitlements: decide"),
        (
            {"entitlements": {**ENTITLEMENTS, "actions": ["read"]}},
            "undeclared kind or action",
        ),
        (
            {"entitlements": {**ENTITLEMENTS, "kinds": [RESOLVED_BY_A_CHANGE]}},
            "resolve submit is not a query",
        ),
        ({"data": DataBinding()}, "need UMF tables"),
        (
            {"stores": {"hooks": ["list_requests"], "stores": STORES}},
            "does not declare: list_requests",
        ),
    ],
)
def test_preparation_refuses_what_does_not_agree(
    tmp_path: Path, more: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        deploy(tmp_path, **more)


async def test_only_an_operation_declared_as_a_job_runs_as_one(tmp_path: Path) -> None:
    given: dict[str, Any] = {
        "may_call": {**MAY_CALL, "submit": ["worker"], "edit": ["member"]},
        "job_operations": ["submit", "edit", "decide"],
    }
    deployment = deploy(tmp_path / "a", **given, **with_jobs("submit", "edit"))
    declared = manifest(tmp_path / "a" / prepare_databricks_app.OWN_BUNDLE)[
        "operations"
    ]
    assert [o["id"] for o in declared if o.get("job")] == ["submit", "edit", "decide"]
    identity = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    batch = identity.batch_actor()
    assert batch == Actor(SP, session=SP_ID, kind="batch")
    assert await identity.check(batch, "submit")
    for name in ("edit", "decide", "list", "tables.submit_request"):
        assert not await identity.check(batch, name)
    assert not await identity.check(Actor(SP, session=SP_ID), "submit")

    with pytest.raises(
        ValueError, match="without `job: true` in the release: get, list$"
    ):
        deploy(tmp_path / "b", **given, **with_jobs("submit", "list", "get"))
    with pytest.raises(ValueError, match="not an application operation: sweep"):
        deploy(tmp_path / "c", **given, **with_jobs("sweep"))
    named: dict[str, Any] = {
        "operations": (*DECLARED, Operation("close_request", True)),
        "may_call": {**MAY_CALL, "close_request": ["worker"]},
        "job_operations": ["close_request"],
    }
    assert deploy(tmp_path / "e", **named)
    jobs = deploy(tmp_path / "f", **named, **with_jobs("close_request")).jobs
    assert jobs is not None and jobs.functions == frozenset({"close_request"})
    given["job_operations"] = ["erase"]
    with pytest.raises(ValueError, match="not declared operations: erase"):
        deploy(tmp_path / "d", **given)


async def nobody(token: str) -> None:
    """A token verifier that knows no one."""


def start(
    release: Released,
    bindings: DatabricksBindings | None,
    verifier: TokenVerifier | None = nobody,
) -> None:
    deployment, folder, archive, approval = release
    material = base64.urlsafe_b64encode(b"m" * 64).decode()
    keys = {"BATTEN_HOST_MATERIAL": material, "BATTEN_LEDGER_KEY": material}
    if deployment.mode == "embedded":
        with patch.dict(os.environ, keys), FakeWorkspace() as workspace:
            embedded_host(
                archive,
                folder,
                approval,
                workspace=workspace,
                database=DSN,
                origin=ORIGIN,
                audit=Path("unused"),
                bindings=bindings,
                identity="headers" if verifier is None else "token",
            )
    else:
        create_app(
            deployment,
            DSN,
            origin=ORIGIN,
            audit=Path("unused"),
            bindings=bindings,
            host_material=b"m" * 64,
            verifier=verifier,
        )


@pytest.mark.parametrize("mode", ["standalone", "embedded"])
def test_the_release_and_the_bindings_must_agree(tmp_path: Path, mode: str) -> None:
    more: dict[str, Any] = {"mode": mode}
    if mode == "embedded":
        more["stores"] = {"stores": STORES}
    own = released(tmp_path / "own", **more)
    bound = DatabricksBindings(execution=ApprovalOperations)
    start(own, bound)
    for missing in (None, DatabricksBindings()):
        with pytest.raises(ValueError, match="must bind `execution`"):
            start(own, missing)
    with pytest.raises(ValueError, match="token verification to read groups"):
        start(own, bound, None)
    folder = tmp_path / "served"
    found, archive, approval = table_deployment(folder, **more)
    served = (found, folder, archive, approval)
    start(served, None)
    with pytest.raises(ValueError, match="no operations of its own"):
        start(served, bound)


def test_an_agent_tool_for_a_table_command_stops_the_start(tmp_path: Path) -> None:
    tool = {
        "operation": "list_requests",
        "description": "List requests.",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    agent = {
        "id": "helper",
        "version": "0.1.0",
        "title": "Helper",
        "instructions": "Help.",
        "alias": "assistant",
        "tools": [tool],
        "max_steps": 2,
    }
    alias = {"id": "assistant", "purpose": "p", "max_output_tokens": 64}
    settings: Mapping[str, object] = {
        "agents": {"agents": [agent]},
        "model": {"aliases": [alias]},
        "stores": {**STORES, "agent": {"schema": "batten_agent"}},
    }
    bound = DatabricksBindings(execution=ApprovalOperations)
    with pytest.raises(ValueError, match="helper has a tool for list_requests"):
        start(released(tmp_path / "a", stores=dict(settings)), bound)
    tool["operation"] = "list"
    with pytest.raises(ValueError, match="the operator must bind them"):
        start(released(tmp_path / "b", stores=dict(settings)), bound)


def test_the_command_line_takes_the_applications_own_tuple(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = bundle(tmp_path / "app.bab", None)
    given = archive.read_bytes()
    for name, value in {
        "identities.json": roster(),
        "roles.json": MAY_CALL,
        "data.json": {
            "provider": "batten.umf_postgres.hosted",
            "settings": DSN_SETTINGS,
        },
        "capabilities.json": {"stores": STORES},
    }.items():
        (tmp_path / name).write_text(json.dumps(value))
    line = [
        "prepare",
        str(archive),
        str(tmp_path),
        str(tmp_path / "identities.json"),
        RESOURCE,
        "--embedded",
        "--capabilities",
        str(tmp_path / "capabilities.json"),
        "--data-binding",
        str(tmp_path / "data.json"),
        "--operations",
        "approval_desk.operations:DECLARED",
        "--operation-roles",
        str(tmp_path / "roles.json"),
        "--job-operation",
        "submit",
        "--entitlements",
        "approval_desk.operations:ENTITLEMENTS",
        "--authors",
        "user:author@example.invalid",
    ]
    monkeypatch.setattr(sys, "argv", line)
    prepare_databricks_app.main()
    written = tmp_path / prepare_databricks_app.OWN_BUNDLE
    made = manifest(written)
    roles = {o["id"]: o["roles"] for o in made["operations"]}
    assert roles == {**MAY_CALL, "edit": []}
    assert [o["id"] for o in made["operations"] if "job" in o] == ["submit"]
    assert made["entitlements"] == ENTITLEMENTS
    resources = [o["resource"] for o in made["operations"] if "resource" in o]
    assert resources == [{"kind": "request", "input": "id", "action": "decide"}]
    assert archive.read_bytes() == given
    digest = hashlib.sha256(written.read_bytes()).hexdigest()
    err = capsys.readouterr().err
    assert f"deploy {written} (sha256 {digest})" in err
    assert "authors: user:author@example.invalid" in err
    line[1] = str(written)
    with pytest.raises(ValueError, match="give another bundle"):
        prepare_databricks_app.main()
