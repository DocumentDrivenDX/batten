"""Serve a prepared Batten Host through the Databricks Apps request gate."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import cast

from batten.asgi import OperationIngress
from batten.contracts import Actor
from batten.runtime import Host
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import BaseRoute, Route

from ._gate import NO_STORE, RequestGate
from ._serving import hostname_of
from .identity import DatabricksPersonIdentities


def create_app(
    host: Host,
    identities: DatabricksPersonIdentities,
    *,
    origin: str,
    api_digest: str,
    max_body_bytes: int,
    additional_routes: tuple[BaseRoute, ...] = (),
) -> Starlette:
    """Mount operation and extension routes behind the same verified person gate."""
    hostname = hostname_of(origin)
    if host.services.identity is not identities or not identities.verifies_tokens:
        raise ValueError("the prepared host must use the request gate's token verifier")
    operations = OperationIngress(host, max_body_bytes, api_digest=api_digest)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None, None]:
        async with host:
            if not await host.admit(host.config.artifact):
                raise RuntimeError("prepared application admission refused")
            yield

    async def invoke(request: Request) -> Response:
        return await operations.invoke(request, cast(Actor, request.state.actor))

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/api/operations/{operation}", invoke, methods=["POST"]),
            *additional_routes,
        ],
    )
    app.add_middleware(
        RequestGate,
        identities=identities,
        hostname=hostname,
        origin=origin,
        log=lambda: host.services.observations,
        headers=NO_STORE,
    )
    return app


__all__ = ["create_app"]
