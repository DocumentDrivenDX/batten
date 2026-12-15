"""Standalone Databricks Apps entry point for a reviewed Batten deployment."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import AsyncGenerator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import TypeVar

import psycopg
import uvicorn
from batten.contracts import Observations
from batten.hosting.local.artifacts import LocalObservations
from batten.jobs.databricks import DatabricksJobs, JsonFactories
from batten.lakebase import LakebaseError
from batten.permissions import PermissionsError
from batten.postgres import StoreUnavailable
from batten.postgres.permissions import LedgerKeys
from batten.umf_postgres.hosted import (
    LOGIN_REJECTED,
    HostedConnection,
    connected,
    connection_failure,
)
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import BaseRoute, Route

from ._capabilities import (
    DatabricksBindings,
    effective_bindings,
    with_ledger,
    with_realtime,
)
from ._credentials import CEILING_SECONDS
from ._data_commands import data_commands, provision_arguments, provision_command
from ._deployment import STANDALONE, Deployment
from ._environment import (
    admit,
    audit_from_environment,
    authors_from_environment,
    key_from_environment,
    origin_from_environment,
    token_seconds_from_environment,
    verifier_from_environment,
)
from ._gate import RequestGate
from ._job import JobRequest, request_from, run_job, summary, wheel_task
from ._job_principal import application_id, check_principal, workspace_user
from ._job_settings import apply, for_definition
from ._permissions_cli import permissions_command
from ._platform_cli import platform_command
from ._realtime import host_built_route, realtime_route
from ._receipts_cli import receipts_prune_command
from ._relational import ConnectionBudget, connection_for, provisioning_connection
from ._routes import credentials_reply, operation_reply, session_reply
from ._serving import Limits, Serving, agent_routes, draining, hostname_of
from ._stage import stage
from ._stores import (
    durable_audit,
    migrate_arguments,
    provision_stores,
    store_family,
    with_settings,
)
from .identity import DatabricksIdentities, TokenVerifier

T = TypeVar("T")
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
        routes.append(realtime_route(bindings.realtime.broker, keepalive, log))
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
) -> Starlette:
    """The deployed app. A deployment that declares hooks or capability settings needs
    `bindings` with a durable permission ledger, or this refuses to build. With a `verifier`,
    a request is admitted only when its forwarded token belongs to the forwarded person.
    Declared realtime channels are served as server-sent events at `/api/realtime/<channel>`,
    and declared agents at `/api/agent`.
    A stores binding with `permissions` builds the ledger and needs `ledger_key`; `authors`
    are recorded on every request the host submits. `store_connections` is the size of the
    stores' pool and `agent_connections` of the agent store's, when the binding names an
    agent schema; `database` carries the limit for the application's own calls.
    `token_seconds` is the longest a person's own token is held for one request."""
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
    )
    given = serving.bindings

    def recording(log: LocalObservations) -> None:
        app.state.log = log

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None, None]:
        async with serving.running(recording) as started:
            app.state.root, app.state.agent_store = started.root, started.agents
            app.state.assets = assets_for(deployment, started.root)
            app.router.routes.extend(
                host_built_route(
                    started.live, given, realtime_keepalive, lambda: started.log
                )
            )
            app.router.routes.extend(agent_routes(started, identities, origin, "/api"))
            app.state.host, app.state.scoped = started.host, deployment.composed
            app.state.purposes = started.purposes
            yield

    app = Starlette(
        lifespan=lifespan,
        routes=app_routes(given, realtime_keepalive, lambda: app.state.log),
    )
    app.state.identities = identities
    app.add_middleware(
        RequestGate,
        identities=identities,
        hostname=hostname,
        origin=origin,
        log=lambda: getattr(app.state, "log", None),
        headers=_HEADERS,
    )
    return app


async def execute_job(
    deployment: Deployment,
    database: HostedConnection | str,
    audit: Path,
    request: JobRequest,
    bindings: DatabricksBindings | None = None,
    ledger_key: bytes | None = None,
    authors: tuple[str, ...] = (),
) -> int:
    bindings = effective_bindings(deployment, bindings, authors)
    keys = None if ledger_key is None else LedgerKeys(ledger_key)
    hosted = connected(database)
    with stage(deployment, hosted) as (provider, _):
        audit.mkdir(parents=True, exist_ok=True, mode=0o700)
        log = LocalObservations(audit, deployment.artifact.id, timeout_ms=30_000)
        try:
            async with store_family(
                deployment, hosted.conninfo, hosted.async_password
            ) as family:
                log.durable = durable_audit(deployment, family)
                live = with_settings(
                    with_realtime(
                        with_ledger(bindings, family, keys), deployment, family
                    ),
                    deployment,
                    family,
                )
                async with draining(live):
                    outcome = await run_job(
                        deployment, provider, log, request, live, family
                    )
        finally:
            await log.aclose()
    print(summary(outcome))
    return 0 if outcome.status == "succeeded" else 1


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
    parser.add_argument("--setting", action="append", default=[], metavar="NAME=VALUE")
    args = parser.parse_args(argv)
    try:
        apply(args.setting)
        admitted = admit(args.bundle, args.deployment)
        request = request_from(
            args.function,
            args.inputs,
            args.run_key,
            args.run_id,
            args.started_by,
            args.issued_at,
        )
        audit = audit_from_environment()
        if admitted.jobs is None:
            raise ValueError("deployment declares no jobs")
        # Before the database is opened or anything is recorded.
        asyncio.run(check_principal(admitted.jobs, workspace_user))
        return asyncio.run(
            execute_job(
                admitted,
                connection_for(admitted.data),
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
                provisioning_connection(admitted.data),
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
    parser.add_argument("--setting", action="append", default=[], metavar="NAME=VALUE")
    args = parser.parse_args(argv)
    try:
        admitted = admit(args.bundle, args.deployment)
        plan = admitted.jobs
        if plan is None:
            raise ValueError("deployment declares no jobs")
        template = json.loads(args.task_template.read_text())
        settings = for_definition(admitted, args.setting)
        task = wheel_task(template, args.bundle_path, args.deployment_path, settings)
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


def apart(command: Callable[..., T], *given: object) -> T:
    """Run an operator command on a thread of its own. Databricks runs a job's entry point in a
    process whose main thread already has an event loop, where `asyncio.run` is refused."""
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(command, *given).result()


UNREACHED = (LakebaseError, StoreUnavailable, psycopg.OperationalError)


def unreached(
    error: LakebaseError | StoreUnavailable | psycopg.OperationalError,
) -> str:
    """Why a command could not use the database. Only a missing or rejected login is a refusal;
    after anything else the work may have begun."""
    native = isinstance(error, psycopg.OperationalError)
    code = connection_failure(error) if native else error.code
    login = isinstance(error, LakebaseError) or code == LOGIN_REJECTED
    return f"{'refused' if login else 'stopped'}: {code}"


def main() -> None:
    commands = {
        "job": job_command,
        "job-definitions": definitions_command,
        "permissions": permissions_command,
        "stores-migrate": stores_migrate_command,
        **data_commands(admit),
        "platform": lambda argv: platform_command(argv, admit),
        "receipts-prune": lambda argv: receipts_prune_command(argv, admit),
    }
    if len(sys.argv) > 1 and sys.argv[1] in commands:
        try:
            code = apart(commands[sys.argv[1]], sys.argv[2:])
        except UNREACHED as error:
            print(f"{sys.argv[1]} {unreached(error)}", file=sys.stderr)
            code = 2
        if code:  # a Databricks job counts any SystemExit as a failed run, 0 included
            raise SystemExit(code)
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
            )
            uvicorn.run(
                app,
                host="0.0.0.0",
                port=int(os.environ["DATABRICKS_APP_PORT"]),
                proxy_headers=False,
                access_log=False,
            )
    except UNREACHED as error:
        parser.exit(2, f"deployment {unreached(error)}\n")
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"deployment refused: {error}\n")


if __name__ == "__main__":
    main()
