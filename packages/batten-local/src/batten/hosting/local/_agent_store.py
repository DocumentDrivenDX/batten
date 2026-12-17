"""The agent session store of the local host (CONTRACT-033), in a schema of the local cluster.

The same two identities as on a deployed host: the administrator creates and migrates the
schema, and the running host opens it as a login that owns nothing. `batten.tether` comes with
the `tether` extra, so it is imported only when the application names an agent schema."""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from batten.umf_postgres.local import LocalTables

if TYPE_CHECKING:
    from tether.client import ClientLimits
    from tether.client.postgres import PostgresResources

LOGIN = "batten_agent_runtime"


class LocalAgentStore:
    """Construction refuses, before anything is created, a store that could not be used."""

    def __init__(
        self,
        tables: LocalTables,
        schema: str,
        application: object,
        limits: ClientLimits | None,
    ) -> None:
        try:
            from batten.tether import agent_store, provision_agent_store
        except ImportError:
            raise ValueError("the agent store needs the tether extra") from None
        if schema == application:
            raise ValueError("the agent store needs a schema of its own")
        self._open, self._provision = agent_store, provision_agent_store
        self._tables, self._schema, self._limits = tables, schema, limits
        self._stack = AsyncExitStack()
        self.resources: PostgresResources | None = None

    async def provision(self) -> None:
        async with self._tables.administrator(LOGIN) as conninfo:
            await self._provision(conninfo, runtime_role=LOGIN, schema=self._schema)

    async def open(self) -> None:
        """Refuses a schema that is missing or at another revision; never migrates. The
        application's limits say how many entries of a turn the store reads."""
        self.resources = await self._stack.enter_async_context(
            self._open(
                self._tables.conninfo(LOGIN),
                schema=self._schema,
                client_limits=self._limits,
            )
        )

    async def aclose(self) -> None:
        await self._stack.aclose()
