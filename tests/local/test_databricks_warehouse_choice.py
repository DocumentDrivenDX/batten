"""A person's warehouse choice through the deployed host, with fakes only.

Nothing here ran against a Databricks workspace or a PostgreSQL database.
"""

from __future__ import annotations

from pathlib import Path

import prepare_databricks_app
import pytest
from batten.capabilities import Context, Proceed
from batten.contracts import (
    Actor,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.governed.databricks import DatabricksSql
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._composition import hosted_execution
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._routes import call_in_scope
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.hosting.local.artifacts import LocalObservations
from batten.permissions import PermissionsError, Store
from batten.runtime import create_host
from batten.settings import WAREHOUSE
from batten.settings.sqlite import SqliteSettings
from test_databricks_capabilities import (
    GOVERNED,
    Api,
    DurableStore,
    Provider,
    approve,
    request_for,
)
from test_databricks_jobs_deployment import JOBS, SP, USER, build, identities

KIM = "user:kim@example.org"


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")
    monkeypatch.setattr(
        prepare_databricks_app,
        "compile_install_statements",
        lambda _command: ["SELECT 1"],
    )


def _roster() -> dict[str, list[dict[str, object]]]:
    people = identities(service=True)
    people["identityBindings"].append({
        "principal": KIM,
        "subject": "789@012",
        "key": "kim-key",
    })
    principals = people["roles"][0]["principals"]
    assert isinstance(principals, list)
    principals.append(KIM)
    return people


def _deployment_for(directory: Path) -> Deployment:
    archive, folder, approval = build(
        directory,
        JOBS,
        _roster(),
        {"hooks": ["submit"], "governed_data": GOVERNED},
    )
    return load(folder, archive, approval)


def _sql(api: Api, choices: SqliteSettings | None, *offered: str) -> DatabricksSql:
    return DatabricksSql(
        api.for_token,
        offered[0],
        lambda name, value: (name, value),
        offered=offered,
        choices=choices,
    )


class _Steps:
    def __init__(self) -> None:
        self.action, self.warehouse = "query", ""

    async def hook(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        del call
        if self.action == "choose":
            await context.catalog().choose_warehouse(self.warehouse)
        else:
            await context.catalog().source("invoices").query(["id"])
        return await proceed()


def _ready(sql: DatabricksSql, ledger: Store, steps: _Steps) -> DatabricksBindings:
    return DatabricksBindings(
        ledger,
        hooks={"submit": steps.hook},
        governed=sql,
        jobs_api=object(),
        jobs_task=lambda _name, _function: {},
    )


async def _admit(
    directory: Path,
    deployment: Deployment,
    ready: DatabricksBindings,
    identity: DatabricksIdentities,
) -> None:
    log = LocalObservations(directory / "gate", deployment.artifact.id, timeout_ms=5000)
    (directory / "gate").mkdir()
    with pytest.raises(PermissionsError):
        await hosted_execution(deployment, ready, identity.credentials, log, Provider())
    assert isinstance(ready.ledger, DurableStore)
    await approve(ready.ledger, deployment)
    await log.aclose()


async def _start(
    directory: Path,
    deployment: Deployment,
    ready: DatabricksBindings,
    identity: DatabricksIdentities,
    name: str,
):
    log = LocalObservations(directory / name, deployment.artifact.id, timeout_ms=5000)
    (directory / name).mkdir()
    execution, gate = await hosted_execution(
        deployment, ready, identity.credentials, log, Provider()
    )
    operations = (Operation("snapshot", False), Operation("submit", True))
    host = create_host(
        HostConfig(deployment.artifact, operations, 2, 5.0),
        HostServices(identity, log, execution, "owned"),
    )
    gate.bind(host)
    return host, log


async def _call(host, identity, steps, actor, token, action, warehouse, key):
    steps.action, steps.warehouse = action, warehouse
    call = OperationCall("submit", {}, actor, key)
    with identity.bind(actor, request_for(token)):
        return await call_in_scope(host, call, True)


async def _removed(directory, deployment, choices, ledger, identity, kim) -> None:
    removed, steps = Api(), _Steps()
    ready = _ready(_sql(removed, choices, "wh-1", "wh-2"), ledger, steps)
    host, log = await _start(directory, deployment, ready, identity, "later")
    async with host:
        assert await host.admit(deployment.artifact)
        refused = await _call(
            host, identity, steps, kim, "tok-kim", "query", "", "7" * 32
        )
        assert refused.status != "succeeded" and removed.statements == []
    await log.aclose()


async def _unchanged(directory, deployment, ledger, identity, person) -> None:
    one, steps = Api(), _Steps()
    ready = _ready(_sql(one, None, "wh-1"), ledger, steps)
    host, log = await _start(directory, deployment, ready, identity, "one")
    async with host:
        assert await host.admit(deployment.artifact)
        refused = await _call(
            host, identity, steps, person, "tok-sam", "choose", "wh-2", "8" * 32
        )
        assert refused.status != "succeeded"
        ran = await _call(
            host, identity, steps, person, "tok-sam", "query", "", "9" * 32
        )
        assert ran.status == "succeeded"
        assert one.warehouses == ["wh-1"] and one.tokens == ["tok-sam"]
    await log.aclose()


async def test_people_choose_a_warehouse_through_the_deployed_host(
    tmp_path: Path,
) -> None:
    """Two people choose on the host path; a batch actor and a removed id do not send SQL."""
    directory = tmp_path / "choice"
    directory.mkdir()
    deployment = _deployment_for(directory)
    choices = SqliteSettings(directory / "settings.sqlite3", deployment.artifact.id)
    ledger, api, steps = DurableStore(), Api(), _Steps()
    identity = DatabricksIdentities(deployment)
    ready = _ready(_sql(api, choices, "wh-1", "wh-2", "wh-3"), ledger, steps)
    await _admit(directory, deployment, ready, identity)
    person, kim = Actor(USER, session="123@456"), Actor(KIM, session="789@012")
    host, log = await _start(directory, deployment, ready, identity, "audit")
    async with host:
        assert await host.admit(deployment.artifact)
        bare = await _call(
            host, identity, steps, person, None, "choose", "wh-2", "1" * 32
        )
        assert bare.status != "succeeded"
        assert await choices.get(USER, WAREHOUSE) is None
        chosen = [
            await _call(host, identity, steps, who, token, "choose", warehouse, key)
            for who, token, warehouse, key in (
                (person, "tok-sam", "wh-2", "2" * 32),
                (kim, "tok-kim", "wh-3", "3" * 32),
            )
        ]
        assert chosen[0].status == chosen[1].status == "succeeded"
        await _call(host, identity, steps, person, "tok-sam", "query", "", "4" * 32)
        await _call(host, identity, steps, kim, "tok-kim", "query", "", "5" * 32)
        assert api.warehouses == ["wh-2", "wh-3"]
        batch = await _call(
            host,
            identity,
            steps,
            identity.batch_actor(),
            None,
            "choose",
            "wh-2",
            "6" * 32,
        )
        assert batch.status != "succeeded"
        assert await choices.get(SP, WAREHOUSE) is None
    await log.aclose()
    await _removed(directory, deployment, choices, ledger, identity, kim)
    await _unchanged(directory, deployment, ledger, identity, person)
