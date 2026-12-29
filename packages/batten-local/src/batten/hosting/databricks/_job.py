from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from batten.capabilities import HostCapabilities
from batten.contracts import (
    Execution,
    HostConfig,
    HostServices,
    Observations,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local.artifacts import parse_json, warn_refused
from batten.postgres import StoreFamily
from batten.runtime import Host, create_host

from ._capabilities import DatabricksBindings, default_bindings
from ._composition import hosted_composition
from ._deployment import EMBEDDED, Deployment
from ._platforms import platform_named
from ._stage import entitlement_source
from .identity import DatabricksIdentities

PACKAGE = "novirhyza-batten-local"
ENTRY_POINT = "batten-databricks"
MAX_INPUT_BYTES = 8192
ENTRY = re.compile(r"[A-Za-z0-9._-]+:[A-Za-z0-9._-]+")
MILLISECONDS = re.compile(r"[0-9]{12,14}")


@dataclass(frozen=True)
class JobRequest:
    function: str
    inputs: Mapping[str, object]
    run_key: str
    started_by: str = ""
    issued_at: str | None = None


def utc_instant(text: str) -> str | None:
    if not text:
        return None
    try:
        if MILLISECONDS.fullmatch(text):
            moment = datetime.fromtimestamp(0, UTC) + timedelta(milliseconds=int(text))
        else:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("the run start is not an ISO 8601 instant") from None
    if moment.tzinfo is None:
        raise ValueError("the run start needs a UTC offset")
    return (
        moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def request_from(
    function: str,
    inputs_text: str,
    run_key: str,
    run_id: str,
    started_by: str,
    issued_at: str = "",
) -> JobRequest:
    if len(inputs_text.encode()) > MAX_INPUT_BYTES:
        raise ValueError("job inputs exceed limit")
    decoded = parse_json(inputs_text or "{}")
    if not isinstance(decoded, dict):
        raise ValueError("job inputs must be an object")
    key = run_key or (f"run-{run_id}" if run_id else "")
    if not key:
        raise ValueError("a run key or run id is required")
    return JobRequest(function, decoded, key, started_by, utc_instant(issued_at))


def invocation_key(request: JobRequest) -> str:
    text = f"{request.function}:{request.run_key}"
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def own_entry(text: str) -> tuple[str, str] | None:
    if not text:
        return None
    if not ENTRY.fullmatch(text):
        raise ValueError("--entry-point needs PACKAGE:NAME")
    package, name = text.split(":")
    return package, name


def check_entry(deployment: Deployment, own: bool) -> None:
    if deployment.jobs is not None and deployment.jobs.scheduled:
        raise ValueError("the host runs these jobs itself, not as a Databricks job")
    if own:
        if deployment.mode != EMBEDDED:
            raise ValueError("the deployment was not prepared for an embedded host")
    elif deployment.own_operations or (
        deployment.composed and default_bindings(deployment, None) is None
    ):
        raise ValueError(
            "the release declares hooks, capabilities or operations of its own, which need"
            " operator bindings;"
            " start its jobs from the application's own entry point with"
            " batten.hosting.databricks.embedded.job_main"
            " (job-definitions --entry-point PACKAGE:NAME)"
        )


@asynccontextmanager
async def job_host(
    deployment: Deployment,
    provider: Execution,
    observations: Observations,
    bindings: DatabricksBindings | None,
    family: StoreFamily | None,
    identity: DatabricksIdentities,
    config: HostConfig,
    stage: bool = True,
) -> AsyncGenerator[tuple[Host, HostCapabilities | None], None]:
    execution, gate, capabilities = await hosted_composition(
        deployment,
        bindings,
        identity.credentials,
        observations,
        provider,
        family,
        stage=stage,
    )
    host = create_host(
        config,
        HostServices(identity, observations, execution, "owned"),
        entitlement_source(deployment, provider, identity),
    )
    gate.bind(host)
    async with host:
        if not await host.admit(deployment.artifact):
            raise RuntimeError("hosted release admission refused")
        yield host, capabilities


async def run_job(
    deployment: Deployment,
    provider: Execution,
    observations: Observations,
    request: JobRequest,
    bindings: DatabricksBindings | None = None,
    family: StoreFamily | None = None,
) -> OperationOutcome:
    plan = deployment.jobs
    if plan is None:
        raise ValueError("deployment declares no jobs")
    if request.function not in plan.functions:
        raise ValueError("function is not declared as a job or schedule")
    warn_refused(deployment.operation_names, deployment.grants)
    identity = DatabricksIdentities(
        replace(deployment, group_roles={}, admitting=frozenset(), group_names=None),
        platform=platform_named(deployment.platform),
    )
    async with job_host(
        deployment,
        provider,
        observations,
        bindings,
        family,
        identity,
        deployment.job_config,
    ) as (host, _):
        actor = identity.batch_actor()
        scope = await host.open_scope(
            actor,
            invocation_key(request),
            deadline_monotonic=host.services.monotonic()
            + deployment.job_seconds(request.function),
            operation=request.function,
        )
        try:
            return await host.invoke(
                OperationCall(
                    request.function,
                    request.inputs,
                    actor,
                    invocation_key(request),
                    scope=scope,
                    issued_at=request.issued_at,
                )
            )
        finally:
            await host.close_scope(scope)


def summary(outcome: OperationOutcome) -> str:
    return json.dumps({"status": outcome.status, "code": outcome.code})


def wheel_task(
    template: Mapping[str, object],
    bundle: str,
    deployment: str,
    settings: Sequence[str] = (),
    entry: tuple[str, str] | None = None,
) -> Callable[[str, str], dict[str, object]]:
    if {"task_key", "python_wheel_task"} & set(template):
        raise ValueError("task template must not set task_key or python_wheel_task")
    package, name = entry or (PACKAGE, ENTRY_POINT)
    command = [] if entry else ["job"]

    def build(_name: str, _function: str) -> dict[str, object]:
        return {
            **template,
            "task_key": "run",
            "python_wheel_task": {
                "package_name": package,
                "entry_point": name,
                "parameters": [
                    *command,
                    bundle,
                    deployment,
                    "--function",
                    "{{job.parameters.function}}",
                    "--inputs",
                    "{{job.parameters.inputs}}",
                    "--run-key",
                    "{{job.parameters.run_key}}",
                    "--run-id",
                    "{{job.run_id}}",
                    "--started-by",
                    "{{job.parameters.started_by}}",
                    "--issued-at",
                    "{{job.start_time.timestamp_ms}}",
                    *settings,
                ],
            },
        }

    return build
