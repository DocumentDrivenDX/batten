"""What a workspace run shares: the config the operator script wrote, a fresh database
credential for every connection, and the connection string to the Lakebase endpoint."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from psycopg.conninfo import make_conninfo

CONFIG: dict[str, str] = {}


def load(path: str) -> None:
    CONFIG.update(json.loads(Path(path).read_text()))


def setting(name: str) -> str:
    return CONFIG[name.lower()]


def credential() -> str:
    from databricks.sdk import WorkspaceClient

    profile = CONFIG.get("profile")
    if CONFIG.get("token"):  # inside a job: a bearer token handed over by the job entry
        client = WorkspaceClient(host=CONFIG["workspace_url"], token=CONFIG["token"])
    else:
        client = WorkspaceClient(profile=profile) if profile else WorkspaceClient()
    return str(client.postgres.generate_database_credential(setting("ENDPOINT")).token)


async def token() -> str:
    """A fresh database credential for every new connection (P3)."""
    return await asyncio.to_thread(credential)


def conninfo() -> str:
    return make_conninfo(
        host=setting("HOST"),
        port=5432,
        dbname=setting("DATABASE"),
        user=setting("USER"),
        sslmode="verify-full",
        sslrootcert=CONFIG.get("sslrootcert", "system"),
    )
