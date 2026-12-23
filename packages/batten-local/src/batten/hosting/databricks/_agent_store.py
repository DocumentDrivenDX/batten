from __future__ import annotations

from collections.abc import AsyncGenerator, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING, Any

from batten.postgres import StoreUnavailable
from batten.umf_postgres.hosted import HostedConnection, connection_failure

from ._agent_operator import AgentOperator
from ._deployment import Deployment

if TYPE_CHECKING:
    from tether.client.postgres import PostgresResources

MISSING = "the agent store needs the tether extra"


def _where(deployment: Deployment, connection: HostedConnection) -> dict[str, Any]:
    pin = deployment.data.pin
    return {
        "password": connection.async_password,
        "lakebase_endpoint": None if pin is None else pin.endpoint,
        "failure_code": connection_failure,
    }


@contextmanager
def _typed() -> Generator[None]:
    from batten.tether import AgentStoreUnavailable

    try:
        yield
    except AgentStoreUnavailable as error:
        raise StoreUnavailable(code=error.code) from None


async def provision_agent_schema(
    deployment: Deployment, admin: HostedConnection, logins: Sequence[str]
) -> None:
    plan = deployment.stores
    if plan is None or plan.agent_schema is None:
        return
    try:
        from batten.tether import provision_agent_store
    except ImportError:
        raise ValueError(MISSING) from None
    with _typed():
        for login in logins:
            await provision_agent_store(
                admin.conninfo,
                runtime_role=login,
                schema=plan.agent_schema,
                **_where(deployment, admin),
            )


@asynccontextmanager
async def opened_agent_store(
    deployment: Deployment,
    hosted: HostedConnection,
    connections: int,
    agents: AgentOperator | None = None,
) -> AsyncGenerator[PostgresResources | None, None]:
    plan = deployment.stores
    if plan is None or plan.agent_schema is None:
        yield None
        return
    try:
        from batten.tether import agent_store
    except ImportError:
        raise ValueError(MISSING) from None
    with _typed():
        async with agent_store(
            hosted.conninfo,
            schema=plan.agent_schema,
            pool_size=connections,
            client_limits=None if agents is None else agents.binding.client_limits,
            **_where(deployment, hosted),
        ) as resources:
            yield resources
