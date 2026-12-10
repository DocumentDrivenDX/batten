"""Serve a prepared Batten Host through the Databricks Apps request gate."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import cast
from urllib.parse import urlsplit

from batten.asgi import OperationIngress
from batten.contracts import Actor
from batten.runtime import Host
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import BaseRoute, Route

from ._gate import RequestGate
from .identity import DatabricksPersonIdentities

_HEADERS = {"cache-control": "no-store", "x-content-type-options": "nosniff"}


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
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or origin != f"https://{url.hostname}":
        raise ValueError("expected canonical Databricks Apps HTTPS origin")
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
    gate = RequestGate(identities, url.hostname, origin, app, _HEADERS)
    app.add_middleware(BaseHTTPMiddleware, dispatch=gate)
    return app


__all__ = ["create_app"]
