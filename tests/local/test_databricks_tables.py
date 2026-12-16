"""A deployment that serves UMF tables: what its bundle must declare, and how the host calls
the table port. Fakes only; no database is reached."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from batten.contracts import Actor, Operation, OperationCall
from batten.hosting.databricks import _deployment
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._environment import material_from_environment
from batten.hosting.databricks._stage import stage
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.tables.execution import TableExecution
from table_deployment import (
    ANA,
    AUTHORIZATION,
    BEN,
    ORIGIN,
    SUBJECTS,
    bundle,
    roles,
    roster,
    table_deployment,
)
from test_databricks_jobs_deployment import JOBS, build, identities

DSN = "host=db.test sslmode=verify-full"


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def person(name: str) -> Actor:
    return Actor(name, session=SUBJECTS[name])


async def test_the_bundle_says_who_may_call_each_table_operation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deployment, _, _ = table_deployment(tmp_path)
    assert "refused: edit_request" in capsys.readouterr().err
    assert deployment.command is None and deployment.worker == b""
    assert {o.id: o.mutation for o in deployment.operations} == {
        "list_requests": False,
        "get_request": False,
        "submit_request": True,
        "edit_request": True,
        "decide_request": True,
    }
    people = DatabricksIdentities(deployment)
    for prefix in ("", "tables."):  # the host asks, then the table port
        assert await people.check(person(ANA), prefix + "submit_request")
        assert await people.check(person(BEN), prefix + "decide_request")
        assert not await people.check(person(ANA), prefix + "decide_request")
        assert not await people.check(person(BEN), prefix + "edit_request")


@pytest.mark.parametrize("authorization", [None, {}])
async def test_a_bundle_that_grants_nothing_allows_nothing(
    tmp_path: Path, authorization: dict[str, object] | None
) -> None:
    """Nobody can hold a role the release does not name, so it has no roster either."""
    with pytest.raises(ValueError, match="unknown or duplicate role"):
        table_deployment(tmp_path, authorization=authorization)


def test_an_operator_cannot_add_a_grant_without_a_new_bundle(tmp_path: Path) -> None:
    _, archive, approval = table_deployment(tmp_path)
    bundle(archive, {**AUTHORIZATION, "edit_request": roles("member")})
    with pytest.raises(ValueError, match="pins differ"):
        load(tmp_path, archive, approval)


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ({"erase_request": roles("member")}, "does not declare"),
        ({"get_request": {"kind": "policy", "profile": "p"}}, "must name roles"),
        ({"get_request": roles()}, "must name roles"),
        ({"get_request": ["member"]}, "invalid action authorization"),
    ],
)
def test_an_unsound_authorization_is_refused(
    tmp_path: Path, declared: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        table_deployment(tmp_path, authorization={**AUTHORIZATION, **declared})


def test_table_commands_are_no_job_functions(
    tmp_path: Path,
) -> None:
    people = roster()
    principal = cast("Any", identities())["identityBindings"][1]
    cast("list[object]", people["identityBindings"]).append(principal)
    jobs = {**JOBS, "jobs": [{"id": "nightly", "function": "submit_request"}]}
    jobs.pop("schedules", None)
    with pytest.raises(ValueError, match="declares its own operations"):
        table_deployment(tmp_path, people=people, jobs=jobs)


def test_a_prepared_worker_has_no_batch_tables(tmp_path: Path) -> None:
    declared = {"batch_tables": {"reads": ["list_requests"]}}
    with pytest.raises(ValueError, match="batch_tables needs a deployment that serves"):
        build(tmp_path, None, identities(service=False), declared)


def test_each_provider_takes_its_own_kind_of_bundle(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    worker, _, _ = build(tmp_path / "w", None, identities(service=False))
    folder = tmp_path / "t"
    _, _, approval = table_deployment(folder)
    with pytest.raises(ValueError, match="tables and no worker"):
        load(folder, worker, approval)


def test_there_is_no_worker_to_stage_and_the_secrets_are_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment, _, _ = table_deployment(tmp_path)
    with pytest.raises(ValueError, match="has no prepared worker"):
        with stage(deployment, ""):
            pytest.fail("staged")
    with pytest.raises(ValueError, match="needs the host material"):
        create_app(deployment, DSN, ORIGIN, tmp_path / "audit")
    monkeypatch.setenv("BATTEN_HOST_MATERIAL", "c2hvcnQ")
    with pytest.raises(ValueError, match="BATTEN_HOST_MATERIAL must be 64 bytes"):
        material_from_environment(deployment)


class Port:
    """Records the last call and answers with what the test sets."""

    def __init__(self, answer: Mapping[str, object]) -> None:
        self.answer, self.sent = answer, dict[str, object]()

    async def prepare(self) -> None: ...

    async def aclose(self) -> None: ...

    async def execute(
        self, actor: Actor, operation: str, inputs: Mapping[str, object], **sent: object
    ) -> Mapping[str, object]:
        self.sent = sent
        return self.answer


def call(operation: str, **more: Any) -> OperationCall:
    return OperationCall(operation, {}, person(ANA), **more)


async def test_a_listing_continues_from_its_cursor() -> None:
    port = Port({"table": {"rows": [], "cursor": None}})
    execution = TableExecution(
        port, (Operation("list", False), Operation("edit", True))
    )
    assert (await execution.invoke(call("list", cursor="next"))).status == "succeeded"
    assert port.sent["cursor"] == "next"
    refused = await execution.invoke(call("edit", key="k", cursor="next"))
    assert refused.status == "invalid"


@pytest.mark.parametrize(
    ("count", "status"), [("0", "precondition_failed"), ("1", "succeeded")]
)
async def test_a_change_to_no_row_is_not_a_success(count: str, status: str) -> None:
    table = {
        "status": "applied",
        "durability": "committed",
        "receipt": {"effects": [{"integerToken": count}]},
    }
    execution = TableExecution(Port({"table": table}), (Operation("edit", True),))
    assert (await execution.invoke(call("edit", key="k"))).status == status


def test_the_deployment_documents_name_the_provider(tmp_path: Path) -> None:
    table_deployment(tmp_path)
    host = json.loads((tmp_path / "host.umf.json").read_text())
    binding = host["extensions"]["batten.host"]["bindings"][0]
    assert binding["provider"] == "batten.umf_postgres.hosted"
    assert binding["placement"] == "in-process"
