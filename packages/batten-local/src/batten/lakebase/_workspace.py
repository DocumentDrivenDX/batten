from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from databricks.sdk import WorkspaceClient


def read_secret(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    env = os.environ if environ is None else environ
    value, path = env.get(name), env.get(f"{name}_FILE")
    if value is not None and path is not None:
        raise ValueError(f"{name} and {name}_FILE are both set")
    if path is None:
        return value
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().rstrip("\r\n")
    except OSError:
        raise ValueError(f"{name}_FILE cannot be read") from None


_HOST: list[bool] = []


def serve_as_service_principal() -> None:
    _HOST[:] = [True]


def workspace_client() -> WorkspaceClient:
    from databricks.sdk import WorkspaceClient

    if not _HOST:
        return WorkspaceClient()
    secret = read_secret("DATABRICKS_CLIENT_SECRET")
    try:
        host, client = os.environ["DATABRICKS_HOST"], os.environ["DATABRICKS_CLIENT_ID"]
    except KeyError:
        raise ValueError(
            "a host needs DATABRICKS_HOST and DATABRICKS_CLIENT_ID"
        ) from None
    if secret is None:
        raise ValueError(
            "a host needs DATABRICKS_CLIENT_SECRET or DATABRICKS_CLIENT_SECRET_FILE"
        )
    return WorkspaceClient(
        host=host, client_id=client, client_secret=secret, auth_type="oauth-m2m"
    )
