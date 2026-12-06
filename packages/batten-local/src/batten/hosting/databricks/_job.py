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
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from batten.contracts import (
    Actor,
    Execution,
    HostConfig,
    HostServices,
    Observations,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local.artifacts import parse_json
from batten.runtime import create_host

from ._capabilities import DatabricksBindings, NoCredentials, hosted_execution
from ._deployment import Deployment, JobsPlan

PACKAGE = "novirhyza-batten-local"
ENTRY_POINT = "batten-databricks"
MAX_INPUT_BYTES = 8192
HOST_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class JobRequest:
    function: str
    inputs: Mapping[str, object]
    run_key: str
    started_by: str = ""


class JobIdentity:
    """Admits the service principal, as a batch actor, for the plan's functions only."""

    def __init__(self, deployment: Deployment, plan: JobsPlan) -> None:
        self._entry = deployment.identities[plan.run_as]
        self._subject, self._functions = plan.run_as, plan.functions

    def actor(self) -> Actor:
        return Actor(self._subject, session=self._entry["id"], kind="batch")

    async def check(self, actor: Actor, operation: str) -> bool:
        return actor == self.actor() and operation in self._functions


def request_from(
    function: str, inputs_text: str, run_key: str, run_id: str, started_by: str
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
    return JobRequest(function, decoded, key, started_by)


def invocation_key(request: JobRequest) -> str:
    """The operation's idempotency key, so a retried Databricks run replays its receipt."""
    text = f"{request.function}:{request.run_key}"
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def timeout_for(plan: JobsPlan, function: str) -> float:
    limits = [
        j.timeout_ms for j in plan.jobs if j.function == function and j.timeout_ms
    ]
    return min([HOST_TIMEOUT_SECONDS, *(ms / 1000 for ms in limits)])


async def run_job(
    deployment: Deployment,
    provider: Execution,
    observations: Observations,
    request: JobRequest,
    bindings: DatabricksBindings | None = None,
) -> OperationOutcome:
    """Run one function. A deployment with hooks or capabilities runs it through the same
    composition as the app, so a hook cannot be skipped by starting the function as a job;
    without `bindings` that is refused."""
    plan = deployment.jobs
    if plan is None:
        raise ValueError("deployment declares no jobs")
    if request.function not in plan.functions:
        raise ValueError("function is not declared as a job or schedule")
    identity = JobIdentity(deployment, plan)
    operations = (Operation("snapshot", False),) + tuple(
        Operation(name, True) for name in deployment.operation_names
    )
    execution, gate = await hosted_execution(
        deployment, bindings, NoCredentials(), observations, provider
    )
    host = create_host(
        HostConfig(
            deployment.artifact,
            operations,
            1,
            timeout_for(plan, request.function),
        ),
        HostServices(identity, observations, execution, "owned"),
    )
    gate.bind(host)
    async with host:
        if not await host.admit(deployment.artifact):
            raise RuntimeError("hosted release admission refused")
        actor = identity.actor()
        scope = await host.open_scope(actor, invocation_key(request))
        try:
            return await host.invoke(
                OperationCall(
                    request.function,
                    request.inputs,
                    actor,
                    invocation_key(request),
                    scope=scope,
                )
            )
        finally:
            await host.close_scope(scope)


def summary(outcome: OperationOutcome) -> str:
    """A bounded line for the job log: status and code, never results or inputs."""
    return json.dumps({"status": outcome.status, "code": outcome.code})


def wheel_task(
    template: Mapping[str, object], bundle: str, deployment: str
) -> Callable[[str, str], dict[str, object]]:
    """A task builder for `JsonFactories`: the operator's compute and libraries, our command.

    `template` carries what Batten cannot know (compute, libraries, environment) and must
    not set the task key or the wheel task. The command reads the job's parameters through
    Databricks dynamic value references, so a scheduled run takes the job's defaults.
    """
    if {"task_key", "python_wheel_task"} & set(template):
        raise ValueError("task template must not set task_key or python_wheel_task")

    def build(name: str, function: str) -> dict[str, object]:
        return {
            **template,
            "task_key": "run",
            "python_wheel_task": {
                "package_name": PACKAGE,
                "entry_point": ENTRY_POINT,
                "parameters": [
                    "job",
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
                ],
            },
        }

    return build
