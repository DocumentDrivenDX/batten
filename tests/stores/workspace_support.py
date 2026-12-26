from __future__ import annotations

import asyncio
import json
from pathlib import Path

from batten.umf_postgres.hosted import root_store
from psycopg.conninfo import make_conninfo

CONFIG: dict[str, str] = {}


def load(path: str) -> None:
    CONFIG.update(json.loads(Path(path).read_text()))


def setting(name: str) -> str:
    return CONFIG[name.lower()]


def credential() -> str:
    from databricks.sdk import WorkspaceClient

    profile = CONFIG.get("profile")
    if CONFIG.get("token"):
        client = WorkspaceClient(host=CONFIG["workspace_url"], token=CONFIG["token"])
    else:
        client = WorkspaceClient(profile=profile) if profile else WorkspaceClient()
    return str(client.postgres.generate_database_credential(setting("ENDPOINT")).token)


async def token() -> str:
    return await asyncio.to_thread(credential)


def conninfo() -> str:
    return make_conninfo(
        host=setting("HOST"),
        port=5432,
        dbname=setting("DATABASE"),
        user=setting("USER"),
        sslmode="verify-full",
        sslrootcert=root_store(None),
    )
