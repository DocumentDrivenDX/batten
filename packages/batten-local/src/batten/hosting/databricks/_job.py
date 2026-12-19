"""Run one declared job function inside a Databricks job, as the environment's service principal.

The process admits the same pinned deployment as the app, then invokes the function as one
operation under the `batten.jobs` service principal named by the host binding. It never
acts as a person: the principal is a `service-principal:` identity that the HTTP identity
adapter cannot resolve, and the identity check here admits only that principal, as a batch
actor, for only the declared functions.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from batten.contracts import (
    Execution,
    HostServices,
    Observations,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local.artifacts import parse_json, warn_refused
from batten.postgres import StoreFamily
from batten.runtime import create_host

from ._capabilities import DatabricksBindings, effective_bindings
from ._composition import hosted_execution
from ._deployment import EMBEDDED, Deployment
from ._stage import entitlement_source
from .identity import DatabricksIdentities

PACKAGE = "novirhyza-batten-local"
ENTRY_POINT = "batten-databricks"
MAX_INPUT_BYTES = 8192
ENTRY = re.compile(r"[A-Za-z0-9._-]+:[A-Za-z0-9._-]+")
MILLISECONDS = re.compile(r"[0-9]{12,14}")  # longer than any date written in digits


@dataclass(frozen=True)
class JobRequest:
    function: str
    inputs: Mapping[str, object]
    run_key: str
    started_by: str = ""
    issued_at: str | None = (
        None  # the run's start, UTC RFC 3339 `Z`; stable across retries
    )


def utc_instant(text: str) -> str | None:
    """`text` as the `YYYY-MM-DDTHH:MM:SS[.ffffff]Z` that `umf.actions.tx/2` takes, or None
    when it is empty. `text` is ISO 8601 with an offset, or milliseconds since the epoch, which
    is what the printed jobs pass: Databricks writes its own ISO start time without an offset.
    A value that is not an instant is refused."""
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
    """Build a request from task arguments; an empty run key falls back to the Databricks run id."""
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
    """The operation's idempotency key, so a retried Databricks run replays its receipt."""
    text = f"{request.function}:{request.run_key}"
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def own_entry(text: str) -> tuple[str, str] | None:
    """`PACKAGE:NAME`, the wheel and the entry point of an application that starts its own
    jobs; None when empty."""
    if not text:
        return None
    if not ENTRY.fullmatch(text):
        raise ValueError("--entry-point needs PACKAGE:NAME")
    package, name = text.split(":")
    return package, name


def check_entry(deployment: Deployment, own: bool) -> None:
    """Whether a job may start here. An application's own entry point needs an embedded
    deployment, which always has the durable audit record; the stock command has no operator
    bindings to give a release that needs them."""
    if own:
        if deployment.mode != EMBEDDED:
            raise ValueError("the deployment was not prepared for an embedded host")
    elif deployment.own_operations or (
        deployment.composed and effective_bindings(deployment, None) is None
    ):
        raise ValueError(
            "the release declares hooks, capabilities or operations of its own, which need"
            " operator bindings;"
            " start its jobs from the application's own entry point with"
            " batten.hosting.databricks.embedded.job_main"
            " (job-definitions --entry-point PACKAGE:NAME)"
        )


async def run_job(
    deployment: Deployment,
    provider: Execution,
    observations: Observations,
    request: JobRequest,
    bindings: DatabricksBindings | None = None,
    family: StoreFamily | None = None,
) -> OperationOutcome:
    """Run one function. A deployment with hooks or capabilities runs it through the same
    composition as the app, so a hook cannot be skipped by starting the function as a job;
    without `bindings` that is refused."""
    plan = deployment.jobs
    if plan is None:
        raise ValueError("deployment declares no jobs")
    if request.function not in plan.functions:
        raise ValueError("function is not declared as a job or schedule")
    warn_refused(deployment.operation_names, deployment.grants)
    # No verifier runs as a batch service principal: group roles need one to be read, and
    # JobIdentity never consults them, so they would only ever refuse construction here.
    identity = DatabricksIdentities(
        replace(deployment, group_roles={}, admitting=frozenset(), group_names=None)
    )
    execution, gate = await hosted_execution(
        deployment, bindings, identity.credentials, observations, provider, family
    )
    host = create_host(
        deployment.job_config,
        HostServices(identity, observations, execution, "owned"),
        # A job is decided by its declared grants, so it reads no rows; the actions that read
        # a record's id are reads here too.
        entitlement_source(deployment, provider, identity.groups),
    )
    gate.bind(host)
    async with host:
        if not await host.admit(deployment.artifact):
            raise RuntimeError("hosted release admission refused")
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
    """A bounded line for the job log: status and code, never results or inputs."""
    return json.dumps({"status": outcome.status, "code": outcome.code})


def wheel_task(
    template: Mapping[str, object],
    bundle: str,
    deployment: str,
    settings: Sequence[str] = (),
    entry: tuple[str, str] | None = None,
) -> Callable[[str, str], dict[str, object]]:
    """A task builder for `JsonFactories`: the operator's compute and libraries, and our
    command or, with `entry` (package, name), the application's own.

    `template` carries what Batten cannot know (compute, libraries, environment) and must
    not set the task key or the wheel task. The command reads the job's parameters through
    Databricks dynamic value references, so a scheduled run takes the job's defaults.
    """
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
