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


def workspace_client() -> WorkspaceClient:
    from databricks.sdk import WorkspaceClient

    secret = read_secret("DATABRICKS_CLIENT_SECRET")
    if secret is None:
        return WorkspaceClient()
    return WorkspaceClient(
        host=os.environ["DATABRICKS_HOST"],
        client_id=os.environ["DATABRICKS_CLIENT_ID"],
        client_secret=secret,
        auth_type="oauth-m2m",
    )
