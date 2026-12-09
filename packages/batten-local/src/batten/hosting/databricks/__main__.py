"""Standalone Databricks Apps entry point for a reviewed Batten deployment."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from html import escape
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import uvicorn
from batten.contracts import (
    Actor,
    HostConfig,
    HostServices,
    Observations,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local.artifacts import LocalObservations, parse_json
from batten.jobs.databricks import DatabricksJobs, JsonFactories
from batten.permissions import PermissionsError
from batten.postgres.permissions import LedgerKeys
from batten.runtime import Host, create_host
from batten.umf_postgres.local.hosted_worker import require_tls_dsn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import BaseRoute, Route

from ._capabilities import (
    DatabricksBindings,
    check_bindings,
    effective_bindings,
    hosted_execution,
    storage_lifecycle,
    with_ledger,
    with_realtime,
)
from ._deployment import Deployment, load
from ._gate import RequestGate
from ._job import JobRequest, request_from, run_job, summary, wheel_task
from ._permissions_cli import permissions_command
from ._platform_cli import platform_command
from ._realtime import host_built_route, realtime_route
from ._stage import stage
from ._stores import ledger_key as decode_ledger_key
from ._stores import migrate_arguments, needs_key, provision_stores, store_family
from .identity import (
    DatabricksIdentities,
    TokenVerifier,
    WorkspaceMe,
)

_HEADERS = {
    "content-security-policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}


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


async def call_in_scope(
    host: Host, call: OperationCall, scoped: bool
) -> OperationOutcome:
    """Hooks run only inside a live scope, so a deployment that has them opens one for the
    signed-in person around the call; others call the host as they always have."""
    if not scoped:
        return await host.invoke(call)
    scope = await host.open_scope(call.actor, uuid.uuid4().hex)
    try:
        return await host.invoke(replace(call, scope=scope))
    finally:
        await host.close_scope(scope)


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
    issued_at, cursor = value.get("issued_at"), value.get("cursor")
    if (
        not set(value) <= {"inputs", "key", "phase", "issued_at", "cursor"}
        or not isinstance(inputs, dict)
        or not all(v is None or isinstance(v, str) for v in (issued_at, cursor))
        or (key is not None and not isinstance(key, str))
        or not isinstance(phase, str)
        or phase not in ("invoke", "observe")
    ):
        raise ValueError("invalid operation envelope")
    call = OperationCall(
        request.path_params["operation"],
        cast(dict[str, object], inputs),
        actor,
        key,
        phase,
        issued_at=cast("str | None", issued_at),
        cursor=cast("str | None", cursor),
    )
    result = await call_in_scope(request.app.state.host, call, request.app.state.scoped)
    statuses = {
        "denied": 403,
        "invalid": 400,
        "precondition_failed": 409,
        "not_found": 404,
        "unavailable": 503,
        "uncertain": 202,
    }
    return JSONResponse(asdict(result), status_code=statuses.get(result.status, 200))


@asynccontextmanager
async def draining(bindings: DatabricksBindings | None) -> AsyncGenerator[None, None]:
    """Open realtime streams end when the app stops, before the host drains."""
    try:
        yield
    finally:
        if bindings is not None and bindings.realtime is not None:
            await bindings.realtime.broker.aclose()


def app_routes(
    bindings: DatabricksBindings | None,
    identities: DatabricksIdentities,
    keepalive: float,
    log: Callable[[], Observations],
) -> list[BaseRoute]:
    """The app's routes. Declared realtime channels stream as the forwarded person, and
    each subscribe is audited on `log()`."""
    routes: list[BaseRoute] = [
        Route("/", index),
        Route("/assets/{name}", asset),
        Route("/api/session", session),
        Route("/api/operations/{operation}", invoke, methods=["POST"]),
    ]
    if bindings is not None and bindings.realtime is not None:
        routes.append(realtime_route(bindings.realtime.broker, keepalive, log))
    return routes


class DrainingServer(uvicorn.Server):
    """uvicorn waits for open connections before it stops the app, and an event stream never
    finishes by itself, so `drain` (end every stream) runs first on shutdown. Apps must exit
    within 15 s of SIGTERM."""

    def __init__(
        self, config: uvicorn.Config, drain: Callable[[], Awaitable[None]]
    ) -> None:
        super().__init__(config)
        self._drain = drain

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        await self._drain()
        await super().shutdown(sockets)


def create_app(
    deployment: Deployment,
    dsn: str,
    origin: str,
    audit: Path,
    bindings: DatabricksBindings | None = None,
    realtime_keepalive: float = 15.0,
    verifier: TokenVerifier | None = None,
    ledger_key: bytes | None = None,
    authors: tuple[str, ...] = (),
) -> Starlette:
    """The deployed app. A deployment that declares hooks or capability settings needs
    `bindings` with a durable permission ledger, or this refuses to build. With a `verifier`,
    a request is admitted only when its forwarded token belongs to the forwarded person.
    Declared realtime channels are served as server-sent events at `/api/realtime/<channel>`.
    A stores binding with `permissions` builds the ledger and needs `ledger_key`; `authors`
    are recorded on every request the host submits."""
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or origin != f"https://{url.hostname}":
        raise ValueError("expected canonical Databricks Apps HTTPS origin")
    bindings = effective_bindings(deployment, bindings, authors)
    check_bindings(deployment, bindings)
    keys = None if ledger_key is None else LedgerKeys(ledger_key)
    identities = DatabricksIdentities(deployment, verifier)
    operations = (Operation("snapshot", False),) + tuple(
        Operation(id, True) for id in deployment.operation_names
    )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None, None]:
        with stage(deployment, dsn) as (provider, root):
            audit.mkdir(parents=True, exist_ok=True, mode=0o700)
            log = LocalObservations(audit, deployment.artifact.id, timeout_ms=30_000)
            try:
                app.state.root, app.state.log = root, log
                app.state.assets = assets_for(deployment, root)
                async with store_family(deployment, dsn) as family:
                    live = with_realtime(
                        with_ledger(bindings, family, keys), deployment, family
                    )
                    app.router.routes.extend(
                        host_built_route(
                            live, bindings, realtime_keepalive, lambda: app.state.log
                        )
                    )
                    execution, gate = await hosted_execution(
                        deployment,
                        live,
                        identities.credentials,
                        log,
                        provider,
                        family,
                    )
                    host = create_host(
                        HostConfig(deployment.artifact, operations, 4, 30.0),
                        HostServices(identities, log, execution, "owned"),
                    )
                    gate.bind(host)
                    async with storage_lifecycle(live), host:
                        if not await host.admit(deployment.artifact):
                            raise RuntimeError("hosted release admission refused")
                        app.state.host, app.state.scoped = host, deployment.composed
                        async with draining(live):
                            yield
            finally:
                await log.aclose()

    app = Starlette(
        lifespan=lifespan,
        routes=app_routes(
            bindings, identities, realtime_keepalive, lambda: app.state.log
        ),
    )
    app.state.identities = identities
    request_gate = RequestGate(
        identities, cast(str, url.hostname), origin, app, _HEADERS
    )
    app.add_middleware(BaseHTTPMiddleware, dispatch=request_gate)
    return app


def verification_from(mode: str, host: str) -> TokenVerifier | None:
    """`token`: the workspace vouches for each request's forwarded token. `headers`: trust the
    Databricks Apps proxy to set the forwarded headers. The operator chooses; there is no
    default, so neither is picked by omission."""
    if mode == "headers":
        return None
    if mode != "token":
        raise ValueError("BATTEN_IDENTITY_VERIFICATION must be headers or token")
    return WorkspaceMe(host.removeprefix("https://").rstrip("/"))


def admit(bundle: Path, deployment: Path) -> Deployment:
    admitted = load(deployment, bundle, os.environ["BATTEN_ENVIRONMENT_SHA256"])
    if os.environ["BATTEN_POSTGRES_RESOURCE"] != admitted.resource:
        raise ValueError("selected PostgreSQL resource differs from deployment")
    return admitted


async def execute_job(
    deployment: Deployment,
    dsn: str,
    audit: Path,
    request: JobRequest,
    bindings: DatabricksBindings | None = None,
    ledger_key: bytes | None = None,
    authors: tuple[str, ...] = (),
) -> int:
    bindings = effective_bindings(deployment, bindings, authors)
    keys = None if ledger_key is None else LedgerKeys(ledger_key)
    with stage(deployment, dsn) as (provider, _):
        audit.mkdir(parents=True, exist_ok=True, mode=0o700)
        log = LocalObservations(audit, deployment.artifact.id, timeout_ms=30_000)
        try:
            async with store_family(deployment, dsn) as family:
                live = with_realtime(
                    with_ledger(bindings, family, keys), deployment, family
                )
                async with draining(live):
                    outcome = await run_job(
                        deployment, provider, log, request, live, family
                    )
        finally:
            await log.aclose()
    print(summary(outcome))
    return 0 if outcome.status == "succeeded" else 1


def key_from_environment(deployment: Deployment) -> bytes | None:
    """The ledger key, read only when the host builds the ledger."""
    if not needs_key(deployment):
        return None
    return decode_ledger_key(os.environ["BATTEN_LEDGER_KEY"])


def authors_from_environment() -> tuple[str, ...]:
    """Identities that wrote the release, comma separated; none when unset."""
    try:
        raw = os.environ["BATTEN_MANIFEST_AUTHORS"]
    except KeyError:
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def job_command(argv: list[str]) -> int:
    """`job BUNDLE DEPLOYMENT --function F ...`: run one declared function as the service principal."""
    parser = argparse.ArgumentParser(prog="batten-databricks job")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--function", required=True)
    parser.add_argument("--inputs", default="{}")
    parser.add_argument("--run-key", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--started-by", default="")
    parser.add_argument("--issued-at", default="")
    args = parser.parse_args(argv)
    try:
        admitted = admit(args.bundle, args.deployment)
        request = request_from(
            args.function,
            args.inputs,
            args.run_key,
            args.run_id,
            args.started_by,
            args.issued_at,
        )
        dsn = require_tls_dsn(os.environ["BATTEN_DATABASE_URL"])
        audit = Path(os.environ["BATTEN_AUDIT_DIRECTORY"])
        return asyncio.run(
            execute_job(
                admitted,
                dsn,
                audit,
                request,
                ledger_key=key_from_environment(admitted),
                authors=authors_from_environment(),
            )
        )
    except (KeyError, OSError, ValueError, RuntimeError, PermissionsError) as error:
        print(f"job refused: {error}", file=sys.stderr)
        return 2


def stores_migrate_command(argv: list[str]) -> int:
    """`stores-migrate BUNDLE DEPLOYMENT --login ROLE ...`: create or upgrade the store schema."""
    args = migrate_arguments(argv)
    try:
        admitted = admit(args.bundle, args.deployment)
        done = asyncio.run(
            provision_stores(
                admitted,
                require_tls_dsn(os.environ["BATTEN_PROVISION_DATABASE_URL"]),
                args.login,
                adopt_roles=args.adopt_roles,
            )
        )
        print(json.dumps(done, sort_keys=True))
        return 0
    except (KeyError, OSError, ValueError) as error:
        print(f"stores-migrate refused: {error}", file=sys.stderr)
        return 2


def definitions_command(argv: list[str]) -> int:
    """`job-definitions BUNDLE DEPLOYMENT`: print Jobs API definitions for `databricks jobs create`."""
    parser = argparse.ArgumentParser(prog="batten-databricks job-definitions")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--task-template", type=Path, required=True)
    parser.add_argument("--bundle-path", required=True)
    parser.add_argument("--deployment-path", required=True)
    args = parser.parse_args(argv)
    try:
        plan = admit(args.bundle, args.deployment).jobs
        if plan is None:
            raise ValueError("deployment declares no jobs")
        template = json.loads(args.task_template.read_text())
        task = wheel_task(template, args.bundle_path, args.deployment_path)
        backend = DatabricksJobs(
            None, JsonFactories(task), plan.prefix, plan.jobs, plan.schedules
        )
        print(json.dumps(backend.definitions(), indent=2, sort_keys=True))
        return 0
    except (KeyError, OSError, ValueError) as error:
        print(f"definitions refused: {error}", file=sys.stderr)
        return 2


def main() -> None:
    commands = {
        "job": job_command,
        "job-definitions": definitions_command,
        "permissions": permissions_command,
        "stores-migrate": stores_migrate_command,
        "platform": lambda argv: platform_command(argv, admit),
    }
    if len(sys.argv) > 1 and sys.argv[1] in commands:
        raise SystemExit(commands[sys.argv[1]](sys.argv[2:]))
    parser = argparse.ArgumentParser(prog="python -m batten.hosting.databricks")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--provision", metavar="RUNTIME_ROLE")
    parser.add_argument("--seed-fixtures", action="store_true")
    args = parser.parse_args()
    try:
        admitted = admit(args.bundle, args.deployment)
        if args.provision:
            with stage(admitted, "") as (provider, _):
                provider.provision(
                    require_tls_dsn(os.environ["BATTEN_PROVISION_DATABASE_URL"]),
                    args.provision,
                    seed=args.seed_fixtures,
                )
            if admitted.stores is not None:
                asyncio.run(
                    provision_stores(
                        admitted,
                        require_tls_dsn(os.environ["BATTEN_PROVISION_DATABASE_URL"]),
                        [args.provision],
                    )
                )
                with stage(admitted, "") as (provider, _):
                    provider.link_outbox(
                        require_tls_dsn(os.environ["BATTEN_PROVISION_DATABASE_URL"])
                    )
        elif args.seed_fixtures:
            raise ValueError("fixture seeding requires explicit provisioning")
        else:
            app = create_app(
                admitted,
                require_tls_dsn(os.environ["BATTEN_DATABASE_URL"]),
                os.environ["BATTEN_APP_ORIGIN"],
                Path(os.environ["BATTEN_AUDIT_DIRECTORY"]),
                verifier=verification_from(
                    os.environ["BATTEN_IDENTITY_VERIFICATION"],
                    os.environ["DATABRICKS_HOST"],
                ),
                ledger_key=key_from_environment(admitted),
                authors=authors_from_environment(),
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
