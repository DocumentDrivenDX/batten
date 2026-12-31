from __future__ import annotations

import asyncio
import json
import os
import subprocess
from base64 import urlsafe_b64encode
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import patch

import pytest
from _release import MATERIAL
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.testing import (
    FakeWorkspace,
    Me,
    approve,
    bindings,
    embedded_host,
    prepare,
    provision,
    run_job,
)
from pgsupport import LOGIN, PROVISIONER, PgServer
from test_databricks_jobs_deployment import (
    JOBS,
    SP_ID,
    bound,
    identities,
    release_archive,
)

ORIGIN = "https://app.example.org"
RESOURCE = "postgres:example/app"


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    monkeypatch.setenv("BATTEN_HOST_MATERIAL", urlsafe_b64encode(MATERIAL).decode())


STORES = {
    "schema": "batten_store",
    "components": ["audit"],
    "sharesApplicationData": True,
}
AUDIT = {"stores": STORES}
AUTHORS = ("user:author@example.invalid",)


def prepared(tmp_path: Path, jobs: dict[str, Any] | None = JOBS, service: bool = True):
    archive = release_archive(tmp_path)
    return prepare(
        archive,
        tmp_path,
        identities(service),
        RESOURCE,
        jobs=jobs,
        capabilities=AUDIT,
        authors=AUTHORS,
    )


def test_prepare_writes_the_documents_and_returns_what_a_host_needs(
    tmp_path: Path,
) -> None:
    found = prepared(tmp_path)
    assert found.folder == tmp_path and found.bundle == tmp_path / "app.bab"
    deployment = load(found.folder, found.bundle, found.digest)
    assert deployment.mode == "embedded" and deployment.jobs is not None
    assert deployment.wheels == ()


def test_bindings_load_the_documents_and_refuse_a_changed_digest(
    tmp_path: Path,
) -> None:
    found = prepared(tmp_path)
    workspace = FakeWorkspace()
    built = bindings(found.bundle, found.folder, found.digest, workspace=workspace)
    assert isinstance(built, DatabricksBindings)
    with pytest.raises(ValueError, match="approval digest differs"):
        bindings(found.bundle, found.folder, "0" * 64, workspace=workspace)


T = TypeVar("T")


def settle(call: Awaitable[T]) -> T:
    async def wait() -> T:
        return await call

    return asyncio.run(wait())


def test_the_fake_answers_the_principal_check_and_the_persons_own_read_over_https() -> (
    None
):
    from batten.hosting.databricks._environment import verification_from
    from batten.hosting.databricks._job_principal import workspace_user

    people = {"tok": Me("123", "person@example.org", {"7": "readers"})}
    with FakeWorkspace(principal=SP_ID, people=people) as fake:
        assert workspace_user() == SP_ID
        verifier = verification_from("token", fake.url)
        assert verifier is not None
        assert settle(verifier("tok")) == (
            "123",
            "person@example.org",
            {"7": "readers"},
        )
        assert settle(verifier("other")) is None
        fake.revoke("tok")
        assert settle(verifier("tok")) is None
        paths = {call.path for call in fake.calls}
        assert "/oidc/v1/token" in paths
    assert "DATABRICKS_HOST" not in os.environ


def test_the_embedded_host_entry_loads_the_documents_and_reads_the_workspace(
    tmp_path: Path,
) -> None:
    found = prepared(tmp_path, None, False)
    with FakeWorkspace() as fake:
        host = embedded_host(
            found.bundle,
            found.folder,
            found.digest,
            workspace=fake,
            database="postgresql://unused",
            origin=ORIGIN,
            audit=tmp_path / "audit",
            bindings=bound(),
            liveness="/up",
            realtime_keepalive=1.0,
        )
        assert isinstance(host, EmbeddedHost)
        with pytest.raises(ValueError, match="approval digest differs"):
            embedded_host(
                found.bundle,
                found.folder,
                "0" * 64,
                workspace=fake,
                database="postgresql://unused",
                origin=ORIGIN,
                audit=tmp_path / "audit",
            )


@pytest.mark.parametrize(
    ("principal", "message"),
    [
        ("ffffffff-1111-2222-3333-444455556666", "does not run as the bound service"),
        (None, "did not say who this job runs as"),
    ],
)
def test_a_job_run_needs_the_workspace_to_name_the_bound_principal(
    tmp_path: Path, principal: str | None, message: str
) -> None:
    found = prepared(tmp_path)
    with FakeWorkspace(principal=principal) as fake:
        with pytest.raises(ValueError, match=message):
            run_job(
                found.bundle,
                found.folder,
                found.digest,
                workspace=fake,
                database="postgresql://unused",
                audit=tmp_path / "audit",
                function="submit",
                run_key="r1",
                bindings=bound(),
            )


@pytest.mark.integration
async def test_provision_installs_the_stores_and_approve_signs_for_the_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> None:
    capabilities = {"stores": {**STORES, "components": ["audit", "permissions"]}}
    archive = release_archive(tmp_path)
    found = prepare(
        archive,
        tmp_path,
        identities(service=False),
        RESOURCE,
        capabilities=capabilities,
        authors=AUTHORS,
    )
    deployment = load(found.folder, found.bundle, found.digest)
    monkeypatch.setenv("BATTEN_LEDGER_KEY", "a" * 43)
    database = new_database(False)
    with patch.object(_deployment, "installed", _deployment.locked):
        done = await provision(
            deployment, pg_server.conninfo(PROVISIONER, database), [LOGIN]
        )
    assert done
    lines = await approve(
        deployment,
        pg_server.conninfo(LOGIN, database),
        FakeWorkspace(),
    )
    assert lines[-1]["summary"] is True and lines[-1]["found"] == 0


def test_tokens_expire_on_the_workspace_clock_and_a_named_route_can_fail() -> None:
    from batten.hosting.databricks._environment import verification_from

    me = Me("123", "person@example.org")
    with FakeWorkspace(people={"tok": me}) as fake:
        fake.add_person("short", me, lifetime=10)
        verifier = verification_from("token", fake.url)
        assert verifier is not None
        assert settle(verifier("short")) is not None
        fake.advance(11)
        assert settle(verifier("short")) is None
        assert settle(verifier("tok")) is not None
        fake.fail("GET", "/api/2.0/preview/scim/v2/Me", 503, after=fake.advance_to(5))
        assert settle(verifier("tok")) is not None
        fake.advance(10)
        assert settle(verifier("tok")) is None
        assert fake.calls[-1].status == 503


def test_the_server_runs_in_a_process_of_its_own(tmp_path: Path) -> None:
    import base64
    import json
    import ssl
    import subprocess
    import sys
    import time
    import urllib.request

    state = tmp_path / "state"
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    command = [sys.executable, "-m", "batten.testing.workspace"]
    server = subprocess.Popen(
        [*command, "up", "--state", str(state), "--principal", SP_ID], env=environment
    )
    try:
        address = state / "address.json"
        for _ in range(900):
            if address.exists():
                break
            time.sleep(0.1)
        found = json.loads(address.read_text())
        context = ssl.create_default_context(cafile=found["ca"])
        basic = base64.b64encode(f"{SP_ID}:{found['principals'][SP_ID]}".encode())
        issued = urllib.request.Request(
            f"{found['url']}/oidc/v1/token",
            data=b"grant_type=client_credentials",
            headers={"Authorization": f"Basic {basic.decode()}"},
        )
        with urllib.request.urlopen(issued, context=context) as reply:
            access = json.load(reply)["access_token"]
        who = urllib.request.Request(
            f"{found['url']}/api/2.0/preview/scim/v2/Me",
            headers={"Authorization": f"Bearer {access}"},
        )
        with urllib.request.urlopen(who, context=context) as reply:
            assert json.load(reply)["userName"] == SP_ID
    finally:
        subprocess.run([*command, "down", "--state", str(state)], env=environment)
        server.wait(timeout=20)


def test_the_cli_shim_answers_the_token_command_from_the_fake(tmp_path: Path) -> None:
    with FakeWorkspace(principal="app-id") as workspace:
        env = {**os.environ, **workspace.env(shim=tmp_path / "bin")}
        out = subprocess.run(
            ["databricks", "auth", "token", "--profile", "P", "--output", "json"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        ).stdout
        assert json.loads(out)["access_token"]
        assert [c.path for c in workspace.calls] == ["/oidc/v1/token"]
        refused = subprocess.run(
            ["databricks", "apps", "list"], env=env, capture_output=True, text=True
        )
        assert refused.returncode != 0
