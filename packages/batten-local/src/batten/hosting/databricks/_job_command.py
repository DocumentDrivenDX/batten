"""One job run as a process: the stock `job` command, and an embedding application's own."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from batten.contracts import Actor, Execution
from batten.hosting.local.artifacts import LocalObservations
from batten.permissions import PermissionsError
from batten.postgres.permissions import LedgerKeys
from batten.umf_postgres.hosted import HostedConnection, connected

from ._capabilities import (
    DatabricksBindings,
    effective_bindings,
    with_ledger,
    with_realtime,
)
from ._composition import storage_lifecycle
from ._deployment import Deployment
from ._environment import (
    admit,
    audit_from_environment,
    authors_from_environment,
    identity_key_from_environment,
    key_from_environment,
    material_from_environment,
)
from ._job import JobRequest, check_entry, request_from, run_job, summary
from ._job_principal import check_principal, workspace_user
from ._job_settings import apply
from ._relational import connection_for
from ._serving import draining
from ._stage import check_execution, stage, stage_tables
from ._stores import durable_audit, store_family, with_settings
from .identity import JobIdentity


def _staged(
    deployment: Deployment,
    hosted: HostedConnection,
    bindings: DatabricksBindings | None,
    material: bytes | None,
    identity_key: str | None = None,
) -> AbstractContextManager[tuple[Execution, Path]]:
    """What answers the function. Over UMF tables it is the application's own code, as in the
    App, but nobody is signed in. No session can be opened as a person, and `JobIdentity` admits
    no table command, so the table port refuses every call. What is left is `batch_tables`,
    from a hook."""
    build = None if bindings is None else bindings.execution
    check_execution(deployment, build)
    if not deployment.data.tables:
        return stage(deployment, hosted)
    if material is None or deployment.jobs is None:
        raise ValueError("a job over UMF tables needs the host material")
    authority = JobIdentity(deployment, deployment.jobs)
    return stage_tables(
        deployment,
        hosted,
        authority,
        material,
        build,
        people=False,
        identity_key=identity_key,
        identify=None if identity_key is None else nobody,
    )


def nobody(_actor: Actor) -> None:
    """A job signs batch work only: nobody is a person in it."""
    return None


async def execute_job(
    deployment: Deployment,
    database: HostedConnection | str,
    audit: Path,
    request: JobRequest,
    bindings: DatabricksBindings | None = None,
    ledger_key: bytes | None = None,
    authors: tuple[str, ...] = (),
    host_material: bytes | None = None,
    identity_key: str | None = None,
) -> int:
    bindings = effective_bindings(deployment, bindings, authors)
    keys = None if ledger_key is None else LedgerKeys(ledger_key)
    hosted = connected(database)
    staged = _staged(deployment, hosted, bindings, host_material, identity_key)
    with staged as (provider, _):
        audit.mkdir(parents=True, exist_ok=True, mode=0o700)
        log = LocalObservations(audit, deployment.artifact.id, timeout_ms=30_000)
        try:
            async with store_family(
                deployment, hosted.conninfo, hosted.async_password
            ) as family:
                log.durable = durable_audit(deployment, family)
                live = with_settings(
                    with_realtime(
                        with_ledger(bindings, family, keys),
                        deployment,
                        family,
                        deployment.identities,
                    ),
                    deployment,
                    family,
                )
                async with storage_lifecycle(live), draining(live):
                    outcome = await run_job(
                        deployment, provider, log, request, live, family
                    )
        finally:
            await log.aclose()
    print(summary(outcome))
    return 0 if outcome.status == "succeeded" else 1


def job_command(
    argv: list[str], bindings: Callable[[], DatabricksBindings] | None = None
) -> int:
    """`job BUNDLE DEPLOYMENT --function F ...`: run one declared function as the service principal.

    `bindings` is an embedding application's, from its own entry point. It is asked for them
    once the settings are applied and the process is known to be the bound principal."""
    parser = argparse.ArgumentParser(prog="batten-databricks job")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--function", required=True)
    parser.add_argument("--inputs", default="{}")
    parser.add_argument("--run-key", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--started-by", default="")
    parser.add_argument("--issued-at", default="")
    parser.add_argument("--setting", action="append", default=[], metavar="NAME=VALUE")
    args = parser.parse_args(argv)
    try:
        apply(args.setting)
        admitted = admit(args.bundle, args.deployment)
        request = request_from(
            args.function,
            args.inputs,
            args.run_key,
            args.run_id,
            args.started_by,
            args.issued_at,
        )
        audit = audit_from_environment()
        if admitted.jobs is None:
            raise ValueError("deployment declares no jobs")
        check_entry(admitted, bindings is not None)
        # Before the database is opened or anything is recorded.
        asyncio.run(check_principal(admitted.jobs, workspace_user))
        given = None if bindings is None else bindings()
        if given is not None and None in (given.jobs_api, given.jobs_task):
            raise ValueError("the bindings need jobs_api and jobs_task")
        return asyncio.run(
            execute_job(
                admitted,
                connection_for(admitted.data),
                audit,
                request,
                given,
                ledger_key=key_from_environment(admitted),
                authors=authors_from_environment(),
                host_material=material_from_environment(admitted),
                identity_key=identity_key_from_environment(admitted),
            )
        )
    except (KeyError, OSError, ValueError, RuntimeError, PermissionsError) as error:
        print(f"job refused: {error}", file=sys.stderr)
        return 2


__all__ = ["execute_job", "job_command"]
