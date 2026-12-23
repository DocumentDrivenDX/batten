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
    for name, value in parsed(items).items():
        if os.environ.setdefault(name, value) != value:
            raise ValueError(f"{name} differs between the job and its compute")


def for_definition(deployment: Deployment, items: Sequence[str]) -> list[str]:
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
