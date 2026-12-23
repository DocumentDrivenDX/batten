from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace as NS
from typing import Any

from table_deployment import roster

SP_ID = "0a1b2c3d-1111-2222-3333-444455556666"
SP = f"service-principal:{SP_ID}"
PREFIX = "batten-example"


class JobsApi:
    def __init__(self, declared: Sequence[dict[str, Any]]) -> None:
        self.started: list[tuple[int, dict[str, str]]] = []
        names = [f"{PREFIX}.job.{spec['id']}" for spec in declared]
        self.ids = {name: number for number, name in enumerate(names, 1)}

    def list(self, name: str) -> Any:
        found = self.ids.get(name)
        return [] if found is None else [NS(job_id=found, settings=NS(name=name))]

    def run_now(
        self, job_id: int, idempotency_token: str, job_parameters: dict[str, str]
    ) -> Any:
        self.started.append((job_id, job_parameters))
        return NS(run_id=7)

    def get_run(self, run_id: int) -> Any:
        return NS(run_id=run_id, state=NS(life_cycle_state="PENDING"))


def with_jobs(*functions: str) -> dict[str, Any]:
    people: dict[str, Any] = roster()
    people["identityBindings"].append({
        "principal": SP,
        "subject": SP_ID,
        "key": "key-worker",
    })
    people["roles"].append({"role": "worker", "principals": [SP]})
    jobs = [
        {"id": f"run-{name.replace('_', '-')}", "function": name} for name in functions
    ]
    plan = {"jobs": jobs, "prefix": PREFIX, "resource": "jobs:workspace/example"}
    return {"people": people, "jobs": plan}
