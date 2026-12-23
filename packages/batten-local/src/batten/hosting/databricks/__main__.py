"""Standalone Databricks Apps entry point for a reviewed Batten deployment."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path

from batten.asgi import IngressDenials
from batten.contracts import Actor, Observations
from batten.hosting.local.artifacts import (
    Companion,
    CompanionListener,
    LocalObservations,
)
from batten.jobs.databricks import DatabricksJobs, JsonFactories
from batten.umf_postgres.hosted import HostedConnection
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import BaseRoute, Route

from ._capabilities import (
    DatabricksBindings,
)
from ._credentials import CEILING_SECONDS
from ._data_commands import data_commands, provision_arguments, provision_command
from ._deployment import STANDALONE, Deployment
from ._environment import (
    admit,
    audit_from_environment,
    authors_from_environment,
    identity_key_from_environment,
    key_from_environment,
    material_from_environment,
    origin_from_environment,
    token_seconds_from_environment,
    verifier_from_environment,
)
from ._gate import RequestGate
from ._job import check_entry, own_entry, wheel_task
from ._job_command import job_command
from ._job_principal import application_id
from ._job_settings import for_definition
from ._permissions_cli import permissions_command
from ._person_cli import person_release_command
from ._platform_cli import platform_command
from ._realtime import host_built_route, realtime_route
from ._receipts_cli import receipts_prune_command
from ._relational import ConnectionBudget, connection_for, provisioning_connection
from ._routes import credentials_reply, operation_reply, session_reply
from ._server import serve
from ._serving import (
    Limits,
    Running,
    Serving,
    agent_routes,
    hostname_of,
    transfer_routes,
)
from ._stores import (
    migrate_arguments,
    provision_stores,
)
from ._unreached import STATUS, UNREACHED, apart, run_command, unreached
from .identity import DatabricksIdentities, TokenVerifier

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
    return session_reply(request.app.state.identities, request)


async def credentials(request: Request) -> Response:
    state = request.app.state
    return credentials_reply(state.identities, request, state.purposes)


async def invoke(request: Request) -> Response:
    state = request.app.state
    return await operation_reply(state.host, request, state.scoped)


def app_routes(
    bindings: DatabricksBindings | None,
    keepalive: float,
    log: Callable[[], Observations],
    identities: DatabricksIdentities,
) -> list[BaseRoute]:
    """The app's routes. Declared realtime channels stream as the forwarded person, and
    each subscribe is audited on `log()`."""
    routes: list[BaseRoute] = [
        Route("/", index),
        Route("/assets/{name}", asset),
        Route("/api/session", session),
        Route("/api/credentials", credentials),
        Route("/api/operations/{operation}", invoke, methods=["POST"]),
    ]
    if bindings is not None and bindings.realtime is not None:
        routes.append(
            realtime_route(
                bindings.realtime.broker,
                keepalive,
                log,
                admitted=identities.still_admitted,
            )
        )
    return routes


def create_app(
    deployment: Deployment,
    database: HostedConnection | str,
    origin: str,
    audit: Path,
    bindings: DatabricksBindings | None = None,
    realtime_keepalive: float = 15.0,
    verifier: TokenVerifier | None = None,
    ledger_key: bytes | None = None,
    authors: tuple[str, ...] = (),
    store_connections: int = 8,
    agent_connections: int = 4,
    token_seconds: float = CEILING_SECONDS,
    host_material: bytes | None = None,
    identity_key: str | None = None,
) -> Starlette:
    """The deployed app. A deployment that declares hooks or capability settings needs
    `bindings` with a durable permission ledger, or this refuses to build. With a `verifier`,
    a request is admitted only when its forwarded token belongs to the forwarded person.
    Declared realtime channels are served as server-sent events at `/api/realtime/<channel>`,
    declared agents at `/api/agent`, and uploads and downloads at `/api/transfers`.
    A stores binding with `permissions` builds the ledger and needs `ledger_key`; `authors`
    are recorded on every request the host submits. `store_connections` is the size of the
    stores' pool and `agent_connections` of the agent store's, when the binding names an
    agent schema; `database` carries the limit for the application's own calls.
    `token_seconds` is the longest a person's own token is held for one request.
    `host_material` is needed when the deployment serves UMF tables, and `identity_key` when
    they are a shared installation (SD-035).
    Serve it with `serve(app, port, app.state.drain)`, so that it ends its event streams and
    its running agent turns on SIGTERM."""
    hostname = hostname_of(origin)
    if deployment.mode != STANDALONE:
        raise ValueError("an embedded deployment is served by its own application")
    identities = DatabricksIdentities(deployment, verifier, token_ceiling=token_seconds)
    serving = Serving(
        deployment,
        database,
        audit,
        identities,
        bindings,
        ledger_key,
        authors,
        Limits(store_connections, agent_connections, token_seconds=token_seconds),
        host_material,
        identity_key,
    )
    given = serving.bindings

    def recording(log: LocalObservations) -> None:
        app.state.log = log

    async def drain() -> None:
        started: Running | None = getattr(app.state, "started", None)
        if started is not None:
            await started.drain()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None, None]:
        async with serving.running(recording) as started:
            app.state.started = started
            app.state.root, app.state.agent_store = started.root, started.agents
            app.state.assets = assets_for(deployment, started.root)
            app.router.routes.extend(
                host_built_route(
                    started.live,
                    given,
                    realtime_keepalive,
                    lambda: started.log,
                    admitted=identities.still_admitted,
                )
            )
            app.router.routes.extend(transfer_routes(started, "/api/transfers"))
            app.router.routes.extend(agent_routes(started, identities, origin, "/api"))
            app.state.host, app.state.scoped = started.host, deployment.composed
            app.state.purposes = started.purposes
            yield

    app = Starlette(
        lifespan=lifespan,
        routes=app_routes(given, realtime_keepalive, lambda: app.state.log, identities),
    )
    app.state.identities, app.state.drain = identities, drain
    app.state.companions = [
        companion_listener(c, identities, app) for c in deployment.companions
    ]
    app.add_middleware(
        RequestGate,
        identities=identities,
        hostname=hostname,
        origin=origin,
        log=lambda: getattr(app.state, "log", None),
        headers=_HEADERS,
    )
    return app


def companion_listener(
    companion: Companion, identities: DatabricksIdentities, app: Starlette
) -> CompanionListener:
    """A bound companion's socket (SD-023): the same operation route as a person's, for the
    companion's service actor, once the host has started. Refusals are audited on the host's
    log by reason class, rate-limited as the request gate's are."""
    denials: list[tuple[Observations, IngressDenials]] = []

    async def dispatch(request: Request, _actor: Actor) -> Response:
        host = getattr(app.state, "host", None)
        if host is None:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return await operation_reply(host, request, app.state.scoped)

    async def refuse(reason: str, actor: Actor | None) -> None:
        log = getattr(app.state, "log", None)
        if log is None:
            return
        if not denials or denials[0][0] is not log:
            denials[:] = [(log, IngressDenials(log))]
        await denials[0][1].refuse(reason, actor)

    return CompanionListener(
        companion, lambda: identities.companion_actor(companion.id), dispatch, refuse
    )


def stores_migrate_command(argv: list[str]) -> int:
    """`stores-migrate BUNDLE DEPLOYMENT --login ROLE ...`: create or upgrade the store schema."""
    args = migrate_arguments(argv)
    try:
        admitted = admit(args.bundle, args.deployment)
        done = asyncio.run(
            provision_stores(
                admitted,
                provisioning_connection(admitted.data),
                args.login,
                adopt_roles=args.adopt_roles,
                platform_extensions=args.platform_extension,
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
    parser.add_argument(
        "--entry-point",
        default="",
        metavar="PACKAGE:NAME",
        help="the application's own wheel entry point, which calls embedded.job_main",
    )
    parser.add_argument("--setting", action="append", default=[], metavar="NAME=VALUE")
    args = parser.parse_args(argv)
    try:
        admitted = admit(args.bundle, args.deployment)
        plan = admitted.jobs
        if plan is None:
            raise ValueError("deployment declares no jobs")
        entry = own_entry(args.entry_point)
        check_entry(admitted, entry is not None)
        template = json.loads(args.task_template.read_text())
        settings = for_definition(admitted, args.setting)
        task = wheel_task(
            template, args.bundle_path, args.deployment_path, settings, entry
        )
        backend = DatabricksJobs(
            None,
            JsonFactories(task),
            plan.prefix,
            plan.jobs,
            plan.schedules,
            # Without it Databricks runs a job as whoever created it.
            job_settings={"run_as": {"service_principal_name": application_id(plan)}},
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
        **data_commands(admit),
        "platform": lambda argv: platform_command(argv, admit),
        "receipts-prune": lambda argv: receipts_prune_command(argv, admit),
        "person-release": lambda argv: person_release_command(argv, admit),
    }
    if len(sys.argv) > 1 and sys.argv[1] in commands:
        run_command(sys.argv[1], commands[sys.argv[1]], sys.argv[2:])
        return
    parser = argparse.ArgumentParser(prog="python -m batten.hosting.databricks")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    provision_arguments(parser)
    args = parser.parse_args()
    try:
        admitted = admit(args.bundle, args.deployment)
        if args.provision:
            apart(provision_command, admitted, args)
        elif args.seed_fixtures:
            raise ValueError("fixture seeding requires explicit provisioning")
        else:
            stores = admitted.stores
            budget = ConnectionBudget.from_environment(
                agents=stores is not None and stores.agent_schema is not None
            )
            app = create_app(
                admitted,
                connection_for(admitted.data, max_concurrent=budget.calls),
                origin_from_environment(),
                audit_from_environment(),
                verifier=verifier_from_environment(),
                ledger_key=key_from_environment(admitted),
                authors=authors_from_environment(),
                store_connections=budget.stores,
                agent_connections=budget.agents,
                token_seconds=token_seconds_from_environment(),
                host_material=material_from_environment(admitted),
                identity_key=identity_key_from_environment(admitted),
            )
            serve(
                app,
                int(os.environ["DATABRICKS_APP_PORT"]),
                app.state.drain,
                app.state.companions,
            )
    except UNREACHED as error:
        parser.exit(STATUS, f"deployment {unreached(error)}\n")
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"deployment refused: {error}\n")


if __name__ == "__main__":
    main()
