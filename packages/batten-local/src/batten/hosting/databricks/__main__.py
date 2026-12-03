"""Standalone Databricks Apps entry point for a reviewed Batten deployment."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from urllib.parse import urlsplit

import uvicorn
from batten.contracts import Actor, HostConfig, HostServices, Operation, OperationCall
from batten.hosting.local.artifacts import LocalObservations, parse_json
from batten.runtime import create_host
from batten.umf_postgres.local.hosted_worker import (
    HostedWorkerPostgres,
    require_tls_dsn,
)
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from ._deployment import Deployment, load

_HEADERS = {
    "content-security-policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}


class DatabricksIdentity:
    def __init__(self, deployment: Deployment):
        self.people = deployment.identities

    def resolve(self, request: Request) -> Actor | None:
        emails = request.headers.getlist("x-forwarded-email")
        subjects = request.headers.getlist("x-forwarded-user")
        if len(emails) != 1 or len(subjects) != 1:
            return None
        user = f"user:{emails[0]}"
        entry = self.people.get(user)
        if entry is None or subjects[0] != entry["id"]:
            return None
        return Actor(user, session=subjects[0])

    async def check(self, actor: Actor, operation: str) -> bool:
        entry = self.people.get(actor.subject)
        return (
            entry is not None
            and actor.session == entry["id"]
            and actor.kind == "person"
        )


@contextmanager
def stage(
    deployment: Deployment, dsn: str
) -> Generator[tuple[HostedWorkerPostgres, Path], None, None]:
    with TemporaryDirectory(prefix="batten-databricks-") as directory:
        root = Path(directory)
        worker = root / "worker.mjs"
        source = root / "application.umf.json"
        worker.write_bytes(deployment.worker)
        source.write_bytes(deployment.source)
        yield (
            HostedWorkerPostgres(
                worker, source, deployment.command, dsn, deployment.identities
            ),
            root,
        )


def assets_for(deployment: Deployment, root: Path) -> Path:
    assets = root / "web"
    assets.mkdir()
    for name, content in deployment.renderer.items():
        (assets / name).write_bytes(content)
    definition = json.loads(deployment.source)
    for payload in definition.get("extensions", {}).values():
        if isinstance(payload, dict):
            payload.pop("samples", None)
    (assets / "definition.json").write_text(json.dumps(definition))
    (root / "index.html").write_text(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{escape(deployment.title)}</title>'
        '<link rel="stylesheet" href="/assets/app.css"><div id="app"></div>'
        '<script type="module" src="/assets/app.js"></script>'
    )
    return assets


async def index(request: Request) -> Response:
    return FileResponse(request.app.state.root / "index.html")


async def asset(request: Request) -> Response:
    name = request.path_params["name"]
    if name not in {"app.js", "app.css", "definition.json"}:
        return Response(status_code=404)
    return FileResponse(request.app.state.assets / name)


async def session(request: Request) -> Response:
    actor = cast(Actor, request.state.actor)
    return JSONResponse({"actor": request.app.state.identities.people[actor.subject]})


async def invoke(request: Request) -> Response:
    actor = cast(Actor, request.state.actor)
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise ValueError("JSON required")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16_384:
            raise ValueError("operation body exceeds limit")
        raw.extend(chunk)
    decoded = parse_json(raw.decode())
    if not isinstance(decoded, dict):
        raise ValueError("operation body must be an object")
    value = cast(dict[str, object], decoded)
    inputs, key, phase = (
        value.get("inputs"),
        value.get("key"),
        value.get("phase", "invoke"),
    )
    if (
        not set(value) <= {"inputs", "key", "phase"}
        or not isinstance(inputs, dict)
        or (key is not None and not isinstance(key, str))
        or not isinstance(phase, str)
        or phase not in ("invoke", "observe")
    ):
        raise ValueError("invalid operation envelope")
    result = await request.app.state.host.invoke(
        OperationCall(
            request.path_params["operation"],
            cast(dict[str, object], inputs),
            actor,
            key,
            phase,
        )
    )
    statuses = {
        "denied": 403,
        "invalid": 400,
        "precondition_failed": 409,
        "unavailable": 503,
        "uncertain": 202,
    }
    return JSONResponse(asdict(result), status_code=statuses.get(result.status, 200))


def create_app(deployment: Deployment, dsn: str, origin: str, audit: Path) -> Starlette:
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or origin != f"https://{url.hostname}":
        raise ValueError("expected canonical Databricks Apps HTTPS origin")
    identities = DatabricksIdentity(deployment)
    operations = (Operation("snapshot", False),) + tuple(
        Operation(id, True) for id in deployment.operation_names
    )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None, None]:
        with stage(deployment, dsn) as (provider, root):
            audit.mkdir(parents=True, exist_ok=True, mode=0o700)
            log = LocalObservations(audit, deployment.artifact.id, timeout_ms=30_000)
            try:
                app.state.root = root
                app.state.assets = assets_for(deployment, root)
                host = create_host(
                    HostConfig(deployment.artifact, operations, 4, 30.0),
                    HostServices(identities, log, provider, "owned"),
                )
                async with host:
                    if not await host.admit(deployment.artifact):
                        raise RuntimeError("hosted release admission refused")
                    app.state.host = host
                    yield
            finally:
                await log.aclose()

    async def request_gate(
        request: Request, next_response: RequestResponseEndpoint
    ) -> Response:
        actor = identities.resolve(request)
        if (
            actor is None
            or request.headers.getlist("x-forwarded-host") != [url.hostname]
            or (
                request.method not in {"GET", "HEAD"}
                and request.headers.getlist("origin") != [origin]
            )
        ):
            response = JSONResponse(
                {"status": "denied", "code": "denied"}, status_code=403
            )
        else:
            request.state.actor = actor
            try:
                response = await next_response(request)
            except (ValueError, RecursionError):
                response = JSONResponse({"status": "invalid"}, status_code=400)
        response.headers.update(_HEADERS)
        return response

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", index),
            Route("/assets/{name}", asset),
            Route("/api/session", session),
            Route("/api/operations/{operation}", invoke, methods=["POST"]),
        ],
    )
    app.state.identities = identities
    app.add_middleware(BaseHTTPMiddleware, dispatch=request_gate)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m batten.hosting.databricks")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--provision", metavar="RUNTIME_ROLE")
    parser.add_argument("--seed-fixtures", action="store_true")
    args = parser.parse_args()
    try:
        admitted = load(
            args.deployment, args.bundle, os.environ["BATTEN_ENVIRONMENT_SHA256"]
        )
        if os.environ["BATTEN_POSTGRES_RESOURCE"] != admitted.resource:
            raise ValueError("selected PostgreSQL resource differs from deployment")
        if args.provision:
            with stage(admitted, "") as (provider, _):
                provider.provision(
                    require_tls_dsn(os.environ["BATTEN_PROVISION_DATABASE_URL"]),
                    args.provision,
                    seed=args.seed_fixtures,
                )
        elif args.seed_fixtures:
            raise ValueError("fixture seeding requires explicit provisioning")
        else:
            app = create_app(
                admitted,
                require_tls_dsn(os.environ["BATTEN_DATABASE_URL"]),
                os.environ["BATTEN_APP_ORIGIN"],
                Path(os.environ["BATTEN_AUDIT_DIRECTORY"]),
            )
            uvicorn.run(
                app,
                host="0.0.0.0",
                port=int(os.environ["DATABRICKS_APP_PORT"]),
                proxy_headers=False,
                access_log=False,
            )
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"deployment refused: {error}\n")


if __name__ == "__main__":
    main()
