"""Two hosts of one release on one database, served over real HTTP.

Each host is its own `create_app` with its own database connection, audit folder and bindings; the
database is the only thing they share. A later check changes what differs between hosts through
`HostSpec` (login, bindings, verifier, deployment) and reads or writes the shared database through
`Hosts.sql`, without changing how a host is started."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import httpx2 as httpx
import psycopg
import uvicorn
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks.identity import TokenVerifier
from batten.umf_postgres.hosted import HostedConnection
from job_process import approve
from lakebase_fake import APP, LakebaseFake, free_port
from table_deployment import ORIGIN, headers
from test_served_tables import KEY, Place

KEEPALIVE = 0.2


@dataclass(frozen=True)
class HostSpec:
    """What may differ between two hosts of one release."""

    name: str
    login: str = APP
    bindings: Callable[[], DatabricksBindings] | None = None
    verifier: TokenVerifier | None = None
    deployment: Deployment | None = None


class Host:
    def __init__(self, spec: HostSpec, app: Any, client: httpx.AsyncClient) -> None:
        self.spec, self.app, self.client = spec, app, client

    @property
    def name(self) -> str:
        return self.spec.name

    def sign(self, person: str) -> dict[str, str]:
        return {**headers(person), "x-forwarded-access-token": person}

    async def call(
        self, person: str, operation: str, key: str | None = None, **inputs: str
    ) -> httpx.Response:
        return await self.client.post(
            f"/api/operations/{operation}",
            headers=self.sign(person),
            json={
                "inputs": inputs,
                "key": None if key is None else uuid5(NAMESPACE_URL, key).hex,
            },
        )

    @asynccontextmanager
    async def stream(self, person: str, channel: str) -> AsyncGenerator[Stream]:
        async with self.client.stream(
            "GET", f"/api/realtime/{channel}", headers=self.sign(person)
        ) as response:
            found = Stream(response)
            if response.status_code == 200:
                await found.until(": open")
            yield found


class Stream:
    """The frames of one open event stream, read as they arrive."""

    def __init__(self, response: httpx.Response) -> None:
        self.status = response.status_code
        self._chunks = response.aiter_text()
        self._seen = ""

    async def until(self, text: str, seconds: float = 3.0) -> None:
        async with asyncio.timeout(seconds):
            while text not in self._seen:
                self._seen += await anext(self._chunks)

    def messages(self) -> list[dict[str, Any]]:
        return [
            json.loads(part.split("data: ", 1)[1])
            for part in self._seen.split("\n\n")
            if part.startswith("event: message")
        ]


class Hosts:
    def __init__(self, place: Place, stack: AsyncExitStack) -> None:
        self.place, self._stack = place, stack
        self.by_name: dict[str, Host] = {}

    def __getitem__(self, name: str) -> Host:
        return self.by_name[name]

    def sql(self, statement: str) -> list[tuple[Any, ...]]:
        return self.place.sql(statement)

    def connect(self, role: str = APP) -> psycopg.Connection[Any]:
        fake = self.place.fake
        return psycopg.connect(
            fake.conninfo(self.place.database, role), autocommit=True
        )

    async def start(self, spec: HostSpec) -> Host:
        place = self.place
        credentials = place.fake.credentials()
        connection = HostedConnection(
            place.fake.conninfo(place.database, spec.login),
            credentials.password_sync,
            credentials.invalidate,
        )
        app = create_app(
            spec.deployment or place.deployment,
            connection,
            ORIGIN,
            place.path / spec.name / "audit",
            spec.bindings() if spec.bindings else place.bindings,
            KEEPALIVE,
            spec.verifier,
            KEY,
            host_material=os.urandom(64),
        )
        port = free_port()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        task = asyncio.create_task(server.serve())
        while not server.started and not task.done():
            await asyncio.sleep(0.01)
        client = await self._stack.enter_async_context(
            httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10)
        )

        async def stop() -> None:
            server.should_exit = True
            await asyncio.wait_for(task, 10)

        self._stack.push_async_callback(stop)
        found = Host(spec, app, client)
        self.by_name[spec.name] = found
        return found


@asynccontextmanager
async def two_hosts(
    fake: LakebaseFake,
    path: Path,
    place: Callable[[LakebaseFake, str, Path], Place],
    specs: tuple[HostSpec, ...] = (HostSpec("first"), HostSpec("second")),
    *,
    prepare: Callable[[LakebaseFake, str], None] | None = None,
    approving: bool = True,
) -> AsyncGenerator[Hosts]:
    """One database, provisioned and (when the release declares capabilities) approved once by
    the operator's path, and a host started for each spec."""
    with fake.database() as database:
        shared = place(fake, database, path)
        await shared.provision()
        if prepare is not None:
            prepare(fake, database)
        if approving:
            await approve(shared)
        async with AsyncExitStack() as stack:
            hosts = Hosts(shared, stack)
            for spec in specs:
                await hosts.start(spec)
            yield hosts


__all__ = ["Host", "HostSpec", "Hosts", "Stream", "two_hosts"]
