"""What a Databricks job process needs to know, passed as task parameters (ADR-018).

Serverless compute sets no environment variables, so the printed definitions carry the approved
pins as `--setting NAME=VALUE`. Anyone who can see a job can read its parameters, so a name that
holds a secret is refused: set that one on the job's compute."""

from __future__ import annotations

import os
from collections.abc import Sequence

from ._deployment import Deployment
from ._job_principal import application_id

NAMES = frozenset({
    "BATTEN_AUDIT_DIRECTORY",
    "BATTEN_ENVIRONMENT_SHA256",
    "BATTEN_LAKEBASE_CA_FILE",
    "BATTEN_MANIFEST_AUTHORS",
    "BATTEN_OTLP_ENDPOINT",
    "BATTEN_OTLP_PROTOCOL",
    "BATTEN_POSTGRES_RESOURCE",
    "DATABRICKS_CLIENT_ID",
    "ENDPOINT_NAME",
    "PGDATABASE",
    "PGHOST",
    "PGPORT",
    "PGUSER",
})
AUDIT_DIRECTORY = "/tmp/batten-audit"


def parsed(items: Sequence[str]) -> dict[str, str]:
    """`NAME=VALUE` items. A refusal names the variable and never its value."""
    found: dict[str, str] = {}
    for item in items:
        name, separator, value = item.partition("=")
        if name not in NAMES:
            raise ValueError("unsupported --setting name")
        if not separator or not value or name in found:
            raise ValueError(f"--setting {name} needs one value")
        found[name] = value
    return found


def apply(items: Sequence[str]) -> None:
    """Set them for this process. A variable the compute sets to something else is refused."""
    for name, value in parsed(items).items():
        if os.environ.setdefault(name, value) != value:
            raise ValueError(f"{name} differs between the job and its compute")


def for_definition(deployment: Deployment, items: Sequence[str]) -> list[str]:
    """The task parameters for an approved deployment, with the operator's `items` on top."""
    plan = deployment.jobs
    if plan is None:
        raise ValueError("deployment declares no jobs")
    found = {
        "BATTEN_AUDIT_DIRECTORY": AUDIT_DIRECTORY,
        "BATTEN_ENVIRONMENT_SHA256": os.environ["BATTEN_ENVIRONMENT_SHA256"],
        "BATTEN_POSTGRES_RESOURCE": deployment.resource,
    }
    if (pin := deployment.data.pin) is not None:
        client = application_id(plan)
        found |= {
            "DATABRICKS_CLIENT_ID": client,
            "ENDPOINT_NAME": pin.endpoint,
            "PGDATABASE": pin.database,
            "PGHOST": pin.host,
            "PGUSER": client,
        }
    found |= parsed(items)
    return [f"--setting={name}={value}" for name, value in sorted(found.items())]


__all__ = ["apply", "for_definition"]
