from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._environment import (
    identity_key_from_environment,
    key_from_environment,
    material_from_environment,
    verification_from,
)
from batten.hosting.databricks._job import check_entry, request_from
from batten.hosting.databricks._job_command import execute_job
from batten.hosting.databricks._job_principal import check_principal, workspace_user
from batten.hosting.databricks._platforms import Platform, platform_named
from batten.hosting.databricks._serving import Limits
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.umf_postgres.hosted import HostedConnection

from ._workspace import FakeWorkspace


def embedded_host(
    bundle: Path,
    deployment: Path,
    digest: str,
    *,
    workspace: FakeWorkspace,
    database: HostedConnection | str,
    origin: str,
    audit: Path,
    bindings: DatabricksBindings | None = None,
    identity: Literal["headers", "token"] = "token",
    limits: Limits | None = None,
    liveness: str = "/healthz",
    realtime_keepalive: float = 15.0,
    platform: Platform | None = None,
) -> EmbeddedHost:
    """The embedded host over the prepared documents, as `EmbeddedHost.from_environment`
    builds it, but on `database`, `origin` and `audit` given here and the person's read
    answered by `workspace`, which the verifier asks over HTTPS. Batten's keys come from the environment, as they do there.
    `bindings` holds only what the application's code supplies. The installed environment
    is not checked: a test process has this package installed."""
    admitted = load(deployment, bundle, digest)
    return EmbeddedHost._create(
        admitted,
        database,
        origin=origin,
        audit=audit,
        verifier=verification_from(identity, workspace.url),
        platform=platform_named(admitted.platform) if platform is None else platform,
        bindings=bindings,
        ledger_key=key_from_environment(admitted),
        limits=limits,
        liveness=liveness,
        realtime_keepalive=realtime_keepalive,
        host_material=material_from_environment(admitted),
        identity_key=identity_key_from_environment(admitted),
    )


def run_job(
    bundle: Path,
    deployment: Path,
    digest: str,
    *,
    workspace: FakeWorkspace,
    database: HostedConnection | str,
    audit: Path,
    function: str,
    inputs: str = "{}",
    run_key: str = "",
    run_id: str = "",
    started_by: str = "",
    issued_at: str = "",
    bindings: DatabricksBindings | None = None,
) -> int:
    """One job run over the prepared documents, as `job_command` runs it: the workspace
    must say, over HTTPS, that the process is the service principal the jobs bind. It returns the exit
    status, and the outcome is printed as the job prints it. Give `bindings` for a run
    through the application's own entry point."""
    admitted = load(deployment, bundle, digest)
    request = request_from(function, inputs, run_key, run_id, started_by, issued_at)
    if admitted.jobs is None:
        raise ValueError("deployment declares no jobs")
    check_entry(admitted, bindings is not None)
    asyncio.run(check_principal(admitted.jobs, workspace_user))
    return asyncio.run(
        execute_job(
            admitted,
            database,
            audit,
            request,
            bindings,
            ledger_key=key_from_environment(admitted),
            host_material=material_from_environment(admitted),
            identity_key=identity_key_from_environment(admitted),
        )
    )
