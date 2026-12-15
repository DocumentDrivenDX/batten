"""A pending release is approved through the approval app, starts, and stops at its next
firing once the approval is revoked. Fakes only: a shared memory ledger stands in for PostgreSQL."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from batten.asgi.approval import StaticRoles, approval_app
from batten.capabilities import Context, Proceed
from batten.contracts import OperationCall
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import NoCredentials
from batten.hosting.databricks._composition import hosted_execution
from batten.hosting.databricks._job import JobRequest, run_job
from batten.permissions import Ledger, PermissionsError, Policy
from starlette.requests import Request
from starlette.testclient import TestClient
from test_databricks_capabilities import (
    Api,
    DurableStore,
    Provider,
    bindings,
    deploy,
)
from test_databricks_jobs_deployment import JOBS, Log

ORIGIN = "https://approvals.example.cloud.databricks.com"
OPS = "user:ops@example.com"


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


async def passthrough(call: OperationCall, context: Context, proceed: Proceed):
    return await proceed()


async def identify(request: Request) -> str | None:
    return request.headers.get("x-test-user")


async def test_approve_run_revoke_and_the_next_firing_is_refused(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, jobs=JOBS)
    store = DurableStore()
    given, _ = bindings(Api(), store)
    ready = replace(
        given,
        jobs_api=object(),
        jobs_task=lambda name, function: {},
        hooks={"submit": passthrough},
    )
    with pytest.raises(PermissionsError, match="permission_pending"):
        await hosted_execution(deployment, ready, NoCredentials(), Log(), Provider())

    app = approval_app(
        Ledger(store, Policy()), identify, StaticRoles({OPS: ["operator"]}), ORIGIN
    )
    client = TestClient(app, base_url=ORIGIN, headers={"x-test-user": OPS})
    for item in client.get("/api/requests").json()["requests"]:
        client.post(
            f"/api/requests/{item['id']}/decide",
            json={"outcome": "approve", "expected_version": item["version"]},
            headers={"origin": ORIGIN},
        )

    provider = Provider()
    outcome = await run_job(
        deployment, provider, Log(), JobRequest("submit", {}, "r1"), ready
    )
    assert outcome.status == "succeeded" and len(provider.calls) == 1

    for grant in client.get("/api/grants").json()["grants"]:
        revoked = client.post(
            f"/api/grants/{grant['grant']}/revoke",
            json={"reason": "stop"},
            headers={"origin": ORIGIN},
        )
        assert revoked.json() == {"status": "revoked"}
    with pytest.raises(PermissionsError, match="permission_revoked"):
        await run_job(
            deployment, provider, Log(), JobRequest("submit", {}, "r2"), ready
        )
    assert len(provider.calls) == 1
