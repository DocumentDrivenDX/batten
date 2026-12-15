"""The agent session store of a deployed host (CONTRACT-033): provisioned with the other stores,
and opened and verified when the host starts.

`batten.tether` comes with the `tether` extra, so it is imported only when a deployment's stores
binding names an agent schema."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from batten.umf_postgres.hosted import HostedConnection
from psycopg import AsyncConnection

from ._deployment import Deployment

if TYPE_CHECKING:
    from tether.client.postgres import PostgresResources

MISSING = "the agent store needs the tether extra"


def _where(deployment: Deployment, connection: HostedConnection) -> dict[str, Any]:
    pin = deployment.data.pin
    return {
        "password": connection.async_password,
        "lakebase_endpoint": None if pin is None else pin.endpoint,
    }


async def provision_agent_schema(
    deployment: Deployment, admin: HostedConnection, logins: Sequence[str]
) -> None:
    """Migrate the agent schema the stores binding names, if any, and let `logins` use it."""
    plan = deployment.stores
    if plan is None or plan.agent_schema is None:
        return
    try:
        from batten.tether import provision_agent_store
    except ImportError:
        raise ValueError(MISSING) from None
    # The agent store reports every failure as a refusal. Connect once first, so that a login
    # the server rejects is reported as that.
    password = admin.async_password
    options: dict[str, Any] = {} if password is None else {"password": await password()}
    first = await AsyncConnection.connect(admin.conninfo, connect_timeout=10, **options)
    await first.close()
    for login in logins:
        await provision_agent_store(
            admin.conninfo,
            runtime_role=login,
            schema=plan.agent_schema,
            **_where(deployment, admin),
        )


@asynccontextmanager
async def opened_agent_store(
    deployment: Deployment, hosted: HostedConnection, connections: int
) -> AsyncGenerator[PostgresResources | None, None]:
    """The agent schema's store, or None when the deployment names none. Refuses a schema that
    is missing or at another revision; never migrates."""
    plan = deployment.stores
    if plan is None or plan.agent_schema is None:
        yield None
        return
    try:
        from batten.tether import agent_store
    except ImportError:
        raise ValueError(MISSING) from None
    async with agent_store(
        hosted.conninfo,
        schema=plan.agent_schema,
        pool_size=connections,
        **_where(deployment, hosted),
    ) as resources:
        yield resources
