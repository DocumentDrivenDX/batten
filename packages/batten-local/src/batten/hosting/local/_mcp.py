from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import cast

from . import LocalRuntime


async def serve_mcp(runtime: LocalRuntime, catalog: Path, subject: str) -> int:
    """The signed-in fixture person's operations as MCP tools on this process's stdio."""
    try:
        from batten.mcp import McpServer, parse_catalog, serve_stdio
    except ImportError as error:
        raise ValueError(
            "MCP needs the mcp extra: pip install 'novirhyza-batten-local[mcp]'"
        ) from error
    settings = json.loads(catalog.read_text(encoding="utf-8"))
    allowed = set(
        cast(Iterable[str], runtime.application.people[subject]["operations"])
    )

    async def permitted(actor: object, operation: str) -> bool:
        return operation in allowed

    server = McpServer(
        parse_catalog(settings),
        runtime.application.operations,
        application=runtime.application.artifact.id,
        name=runtime.application.listing.slug,
        version=runtime.application.artifact.digest[:12],
        permitted=permitted,
    )
    async with runtime.host:
        if not await runtime.host.admit(runtime.application.artifact):
            raise ValueError("app admission refused")
        actor = runtime.identities.resolve(runtime.identities.login(subject))
        if actor is None:
            raise ValueError("local fixture identity unavailable")
        await serve_stdio(server, actor, runtime.host.invoke)
    return 0
