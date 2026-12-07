"""Compose universal Batten and Lintel interfaces with a native D1 binding."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager

from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Identity,
    Observations,
    Operation,
)
from batten.d1 import D1BatchAdapter, D1Route
from batten.d1.writes import D1ReadWriteExecution, D1WriteArtifact, D1WriteRoute
from batten.lintel import (
    D1ExposureRecordRoot,
    ExposureConfig,
    LintelExecution,
    d1_selected_capabilities,
)
from batten.lintel.asgi import HostScopeIngress
from batten.runtime import Host, create_host
from fastapi import FastAPI
from lintel.graphql import create_router
from lintel.node_id import StringKeyNodeCodec
from lintel.ports import ElementRef
from lintel.projection import AdmittedPreparedApi
from starlette.requests import Request
from starlette.types import ASGIApp

from .binding import D1PrimaryBatch


def _validate_key(
    _module: str, _record: str, key_id: str, components: tuple[object, ...]
) -> tuple[object, ...]:
    if key_id != "primary" or len(components) != 1:
        raise ValueError("D1 requires the declared single string primary key")
    wrapper = components[0]
    component = (
        wrapper["string"]
        if isinstance(wrapper, Mapping) and set(wrapper) == {"string"}
        else None
    )
    if type(component) is not str or not component or "\x00" in component:
        raise ValueError("D1 requires a nonempty string key")
    return (component,)


@asynccontextmanager
async def request_application(
    database: object,
    write: D1WriteArtifact,
    prepared: AdmittedPreparedApi,
    resolve_actor: Callable[[Request], Awaitable[Actor | None]],
    identity: Identity,
    observations: Observations,
    cursor_secret: bytes,
) -> AsyncGenerator[tuple[ASGIApp, Host]]:
    """Caller supplies admitted artifacts and the verified person-to-owner mapping."""
    artifact = write.read
    application = ArtifactRef(prepared.application, artifact.source_digest)
    wrappers = {"string": "string", "boolean": "boolean", "decimal": "decimalToken"}
    roots = tuple(
        D1ExposureRecordRoot(
            ref=record.lookup,
            host_operation=f"records.{record.source.element.lower()}",
            source_digest=artifact.source_digest,
            artifact_digest=artifact.digest,
            binding_digest=artifact.digest,
            primary_key_id=record.key_id,
            fields=tuple(field.source for field in record.fields),
            key_wrappers=("string",),
            field_wrappers=tuple(
                (field.source, wrappers[field.scalar]) for field in record.fields
            ),
        )
        for record in prepared.records
    )
    exposure = ExposureConfig(
        application,
        prepared.api_digest,
        artifact.source_digest,
        (),
        dict(prepared.capabilities),
        roots,
    )
    routes = {
        root.host_operation: D1Route(root.ref.id, root.primary_key_id) for root in roots
    }
    operations = (
        *(
            Operation(root.host_operation, False, ("get_many", "connection"))
            for root in roots
        ),
        Operation("tasks.join", False),
        Operation("notes.update", True),
    )
    pins = d1_selected_capabilities(exposure, artifact, prepared, include_joined=True)
    binding = D1BatchAdapter(D1PrimaryBatch(database))
    execution = D1ReadWriteExecution(
        binding,
        write,
        routes,
        {"notes.update": D1WriteRoute("Note", "update")},
        joined_routes={"tasks.join": "TaskNote"},
        cursor_secret=cursor_secret,
        capability_pins=pins,
    )
    capabilities = execution.capabilities()
    host = create_host(
        HostConfig(application, operations, 16, 20.0, capabilities),
        HostServices(identity, observations, execution, ownership="owned"),
    )
    try:
        await host.start()
        if not await host.admit(application):
            raise ValueError("D1 Host did not admit its pinned artifact")
        lintel = LintelExecution(
            host, exposure, d1_artifact=artifact, prepared_api=prepared
        )
        codec = StringKeyNodeCodec.for_prepared_api(
            prepared,
            {
                (ElementRef(root.ref.module, root.ref.id), "primary"): _validate_key
                for root in roots
            },
        )
        maximum = 8_388_608
        ingress = HostScopeIngress(
            host,
            api_digest=prepared.api_digest,
            resolve_actor=resolve_actor,
            max_response_bytes=maximum,
        )
        graphql = FastAPI()
        graphql.include_router(
            create_router(prepared, lintel, codec, ingress.resolve_context)
        )
        yield ingress.wrap(graphql), host
    finally:
        await host.aclose()
