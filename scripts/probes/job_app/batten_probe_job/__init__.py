"""A fabricated embedded application's job entry point, for `scripts/workspace_host.py` only.

Its one operation, `write`, is a hook that answers without the application's tables, so the run leaves the
host's own audit record as the observable effect. `main` gives `job_main` bindings that read the
ledger key from the secret scope named in `scope` (written into the wheel when it is built),
as the job's service principal. The tables are replaced by a stand-in, as in the host probe
App."""

from __future__ import annotations

import base64
import os
import platform
import sys
from collections.abc import Generator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any

from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import _job_command
from batten.hosting.databricks.embedded import DatabricksBindings, job_main
from databricks.sdk import WorkspaceClient


class StandIn:
    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        raise RuntimeError("no application in this probe")

    async def aclose(self) -> None:
        return None


@contextmanager
def stage(*_: object, **__: object) -> Generator[tuple[StandIn, Path], None, None]:
    yield StandIn(), Path("/tmp")


async def write(call: OperationCall, context: Any, proceed: Any) -> OperationOutcome:
    print(f"write ran as {call.actor.subject} ({call.actor.kind})", flush=True)
    return OperationOutcome("succeeded", call.key or "", {"wrote": True})


def bindings() -> DatabricksBindings:
    client = WorkspaceClient()
    scope = files("batten_probe_job").joinpath("scope").read_text().strip()
    raw = client.secrets.get_secret(scope, "ledger-hmac").value or ""
    os.environ["BATTEN_LEDGER_KEY"] = base64.b64decode(raw).decode()
    return DatabricksBindings(
        hooks={"write": write},
        execution=lambda *_: StandIn(),
        jobs_api=client.jobs,
        jobs_task=lambda _name, _function: {},
    )


def main() -> None:
    print(f"machine {platform.machine()} python {sys.version.split()[0]}", flush=True)
    setattr(_job_command, "stage_tables", stage)
    os.environ["BATTEN_HOST_MATERIAL"] = base64.b64encode(os.urandom(64)).decode()
    job_main(bindings)
