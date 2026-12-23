"""The studio records as a Databricks App: the embedded host, the application's own Python
operations and the operator's hooks, in one Python process.

Start it with `python app.py`. The operator prepares the deployment, installs the tables and
approves the permission requests first; see README.md."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from batten.hosting.databricks.embedded import DatabricksBindings, EmbeddedHost
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from studio_records.hooks import HOOKS
from studio_records.operations import StudioRecords

HERE = Path(__file__).resolve().parent


def create_app(batten: EmbeddedHost) -> Starlette:
    async def page(request: Request) -> Response:
        """What the studio's page would read: one operation, as the signed-in person."""
        found = await batten.invoke(request, "studio_page", {})
        return JSONResponse(
            {"status": found.status, "page": found.result},
            status_code=200 if found.status == "succeeded" else 409,
        )

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with batten.open():
            yield

    app = Starlette(
        lifespan=lifespan,
        routes=[Route("/", page), Mount("/api", app=batten.api)],
    )
    app.add_middleware(batten.gate)  # last, so that it runs first
    return app


def main() -> None:
    batten = EmbeddedHost.from_environment(
        HERE / "deployment" / "application.bab",
        HERE / "deployment",
        bindings=DatabricksBindings(execution=StudioRecords, hooks=HOOKS),
    )
    batten.serve(create_app(batten))


if __name__ == "__main__":
    main()
