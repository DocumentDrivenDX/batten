"""An application that keeps its own pages and embeds a Batten host, as a Databricks App.

Start it with `python app.py`. The operator prepares and provisions the deployment first; see
README.md. This is an example of the wiring, not an application."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from uuid import uuid4

from batten.hosting.databricks.embedded import DatabricksBindings, EmbeddedHost
from batten.umf_postgres.local.app_engine import AppAnswer, AppCall
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route

HERE = Path(__file__).resolve().parent


class Engine:
    """The application's own rules. A real one returns the row changes of an action; Batten applies
    all of them or none."""

    def __init__(self, definition: Mapping[str, object]) -> None:
        self.definition = definition

    def answer(self, call: AppCall) -> AppAnswer:
        return AppAnswer({"ok": True})


def create_app(batten: EmbeddedHost) -> Starlette:
    async def home(request: Request) -> Response:
        person = request.state.actor.subject.removeprefix("user:")
        return HTMLResponse(f"<!doctype html><title>Example</title><p>{escape(person)}")

    async def submit(request: Request) -> Response:
        """One of the application's own routes. Batten checks and records the call. An action
        that changes data needs a key: the same key again returns the first result."""
        key = request.headers.get("idempotency-key") or uuid4().hex
        result = await batten.invoke(request, "submit", {"note": "fabricated"}, key=key)
        done = result.status == "succeeded"
        return JSONResponse({"status": result.status}, status_code=200 if done else 409)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with batten.open():
            yield

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", home),
            Route("/submit", submit, methods=["POST"]),
            Mount("/api", app=batten.api),
        ],
    )
    app.add_middleware(batten.gate)  # last, so that it runs first
    return app


def main() -> None:
    batten = EmbeddedHost.from_environment(
        HERE / "app.bab",
        HERE / "deployment",
        bindings=DatabricksBindings(engine=Engine),
    )
    batten.serve(create_app(batten))


if __name__ == "__main__":
    main()
