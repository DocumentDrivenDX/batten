from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

import uvicorn
from batten.asgi import AppListing
from batten.contracts import OperationCall
from batten.tables import TablePort
from batten.tables.execution import TableExecution
from batten.umf_postgres.local import PreparedLocalInstall, initialize

from . import LocalApplication, LocalRuntime, LocalSettings
from ._app_cli import run_bundled_app
from ._arguments import ArgumentParser
from ._bundle import Bundle, archive_files, load_bundle, parse_json, read_application
from ._mcp import serve_mcp
from ._prepared_cli import run_prepared
from ._server import GRACE_SECONDS, ReadyServer

_SUBJECT = "local"


def _definition(bundle: Bundle, model: Path, assets: Path) -> LocalApplication:
    ids = [operation.id for operation in bundle.operations]

    def execution(tables: TablePort, subjects: object) -> TableExecution:
        return TableExecution(tables, bundle.operations)

    return LocalApplication(
        AppListing("bundle", bundle.title, "Local declarative application", "app.svg"),
        bundle.artifact,
        model,
        assets,
        bundle.operations,
        {
            _SUBJECT: {
                "profile": {"name": "Local"},
                "operations": ids + ["tables." + name for name in ids],
            }
        },
        {_SUBJECT: "batten_bundle_local"},
        {},
        {
            "module": bundle.module,
            "schema": "app_data",
            "ownerRole": "batten_bundle_owner",
            "personRole": "batten_bundle_person",
            "batchRole": "batten_bundle_batch",
            "groupRoles": {},
        },
        execution,
    )


async def _call(
    runtime: LocalRuntime, args: argparse.Namespace, inputs: dict[str, object]
) -> int:
    async with runtime.host:
        if not await runtime.host.admit(runtime.application.artifact):
            raise ValueError("app admission refused")
        actor = runtime.identities.resolve(runtime.identities.login(_SUBJECT))
        if actor is None:
            raise ValueError("local fixture identity unavailable")
        outcome = await runtime.host.invoke(
            OperationCall(
                args.operation,
                inputs,
                actor,
                args.key,
                args.phase,
                issued_at=args.issued_at,
                cursor=args.cursor,
            )
        )
    print(json.dumps(asdict(outcome), ensure_ascii=False))
    return 0 if outcome.status == "succeeded" else 1


async def _serve(runtime: LocalRuntime) -> int:
    port = runtime.settings.port
    print(f"Batten local app: http://127.0.0.1:{port}/", flush=True)
    server = ReadyServer(
        uvicorn.Config(
            runtime.app(),
            host="127.0.0.1",
            port=port,
            proxy_headers=False,
            access_log=False,
            log_level="warning",
            timeout_graceful_shutdown=GRACE_SECONDS,
        ),
        runtime.drain,
    )
    await server.serve()
    return 0


def _check_install_args(args: argparse.Namespace, *, prepared: bool) -> None:
    if (args.postgres_install is None) != (args.postgres_install_sha256 is None):
        raise ValueError("supply both --postgres-install and --postgres-install-sha256")
    if args.postgres_install is not None:
        if not (args.init or args.readmit):
            raise ValueError("--postgres-install is only used with --init or --readmit")
        if not prepared:
            raise ValueError("--postgres-install requires a prepared bundle or command")
    elif prepared and (args.init or args.readmit):
        raise ValueError(
            "prepared initialization requires an approved PostgreSQL install plan"
        )
    if args.shared and (prepared or not args.init):
        raise ValueError("--shared applies to --init of a bundle without a worker")


def _refuse_worker_options(args: argparse.Namespace) -> None:
    for given, flag in (
        (args.profile, "--profile"),
        (args.allow_ungated_network, "--allow-ungated-network"),
        (args.max_request_bytes is not None, "--max-request-bytes"),
        (getattr(args, "companion", None), "--companion"),
    ):
        if given:
            raise ValueError(f"{flag} applies only to a bundle with a prepared worker")


def _refuse_mcp_options(args: argparse.Namespace, files: set[str]) -> None:
    other = (
        "worker.mjs" in files
        or args.readmit
        or args.prepared is not None
        or args.operation
    )
    if args.mcp_catalog is not None and other:
        raise ValueError(
            "--mcp-catalog serves a bundle without a worker; it takes no "
            "--prepared, --readmit or --operation"
        )


async def _run_open(
    runtime: LocalRuntime, args: argparse.Namespace, inputs: dict[str, object]
) -> int:
    if args.mcp_catalog is not None:
        return await serve_mcp(runtime, args.mcp_catalog, _SUBJECT)
    if args.operation is not None:
        return await _call(runtime, args, inputs)
    return await _serve(runtime)


async def _run(args: argparse.Namespace) -> int:
    files = archive_files(args.bundle)
    prepared = "worker.mjs" in files or args.prepared is not None
    _check_install_args(args, prepared=prepared)
    _refuse_mcp_options(args, set(files))
    if "worker.mjs" in files or args.readmit:
        return await run_bundled_app(args, files)
    _refuse_worker_options(args)
    if args.prepared is not None:
        return await run_prepared(args)
    if args.prepared_sha256 is not None or args.actor is not None:
        raise ValueError("--prepared is required for prepared-mode options")
    bundle = load_bundle(args.bundle)
    data = (args.data or Path(".local/bundles") / bundle.artifact.digest).resolve()
    settings = LocalSettings(data, args.port, 4, 30.0, 16_384, 128, 3600.0)
    if not args.init and not (data / "pgdata/PG_VERSION").is_file():
        raise ValueError("explicit local initialization required; use --init")
    parsed = parse_json(args.inputs)
    if not isinstance(parsed, dict):
        raise ValueError("operation inputs must be a JSON object")
    inputs = cast(dict[str, object], parsed)
    if args.operation is not None and args.operation not in {
        op.id for op in bundle.operations
    }:
        raise ValueError("unknown bundle operation")
    with TemporaryDirectory(prefix="batten-bundle-") as directory:
        root = Path(directory)
        model = root / "application.umf.json"
        model.write_bytes(bundle.source)
        assets = root / "web"
        assets.mkdir()
        title = escape(bundle.title)
        operations = ", ".join(escape(op.id) for op in bundle.operations)
        (assets / "index.html").write_text(
            f"<!doctype html><html lang=en><meta charset=utf-8><title>{title}</title>"
            f"<h1>{title}</h1><p>Local operation API</p><p>{operations}</p></html>",
            encoding="utf-8",
        )
        runtime = LocalRuntime(_definition(bundle, model, assets), settings)
        if args.init:
            await runtime.initialize(shared=args.shared)
        await runtime.open()
        try:
            return await _run_open(runtime, args, inputs)
        finally:
            await runtime.aclose()


def _artifact(path: Path) -> bytes:
    size = 32 * 1024 * 1024
    with path.open("rb") as source:
        payload = source.read(size + 1)
    if not payload or len(payload) > size:
        raise ValueError("prepared table artifact size differs")
    return payload


async def _tables_install(args: argparse.Namespace) -> int:
    _, source, _ = read_application(args.bundle)
    settings = _artifact(args.config)
    if sha256(settings).hexdigest() != args.config_sha256:
        raise ValueError("prepared role settings digest differs")
    config = parse_json(settings.decode("utf-8"))
    if not isinstance(config, dict) or set(config) != {
        "configuration",
        "people",
        "memberships",
    }:
        raise ValueError(
            "local role settings require configuration, people, and memberships"
        )
    prepared = PreparedLocalInstall(
        _artifact(args.prepared_migration),
        args.artifact_sha256,
        _artifact(args.binding),
        args.binding_sha256,
        args.approve_digest,
    )
    with TemporaryDirectory(prefix="batten-install-") as directory:
        root = Path(directory)
        model = root / "application.umf.json"
        model.write_bytes(source)
        await initialize(
            args.data.resolve(),
            model,
            config["configuration"],
            config["people"],
            config["memberships"],
            prepared=prepared,
        )
    return 0


def _add_call_arguments(run: ArgumentParser) -> None:
    """One operation call on a running host: who signs, which operation, and its inputs."""
    run.add_argument("--actor")
    run.add_argument("--operation")
    run.add_argument("--inputs", default="{}")
    run.add_argument("--key")
    run.add_argument("--issued-at")
    run.add_argument("--cursor")
    run.add_argument("--phase", choices=("invoke", "observe"), default="invoke")


def main() -> None:
    parser = ArgumentParser(prog="batten")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("bundle", type=Path)
    run.add_argument("--data", type=Path)
    run.add_argument("--port", type=int, default=8820)
    run.add_argument(
        "--init", action="store_true", help="explicitly initialize a fresh local store"
    )
    run.add_argument(
        "--shared",
        action="store_true",
        help="with --init: install the tables on UMF's shared profile, naming nobody",
    )
    run.add_argument(
        "--readmit",
        action="store_true",
        help="admit a new release on an existing store with the same tables and supported field additions",
    )
    run.add_argument(
        "--prepared", type=Path, help="separately trusted native command artifact"
    )
    run.add_argument("--prepared-sha256")
    run.add_argument(
        "--postgres-install", type=Path, help="build-issued SQL installation plan"
    )
    run.add_argument("--postgres-install-sha256")
    run.add_argument(
        "--profile",
        type=Path,
        action="append",
        help="operator profile layer for secrets and connections (repeatable; later wins)",
    )
    run.add_argument(
        "--allow-ungated-network",
        action="store_true",
        help="local development only: run hooks on Node 22.13+ that does not deny the network "
        "(egress allowlists are then not enforced at the process boundary)",
    )
    run.add_argument(
        "--max-request-bytes",
        type=int,
        metavar="BYTES",
        help="largest operation request body a bundled app takes "
        "(default 16384, at most 1048576)",
    )
    run.add_argument(
        "--mcp-catalog",
        type=Path,
        help="serve the bundle's operations as MCP tools on stdio, as the local person "
        "(needs the mcp extra; the file is a batten.mcp/1 catalog)",
    )
    run.add_argument(
        "--companion",
        action="append",
        metavar="ID=SOCKET",
        help="serve a companion the release declares on a Unix socket at this absolute path "
        "(SD-023); its token is written beside the socket at each start (repeatable)",
    )
    _add_call_arguments(run)
    install = commands.add_parser(
        "tables-install", help="install approved PostgreSQL table artifacts"
    )
    install.add_argument("bundle", type=Path)
    install.add_argument("--data", type=Path, required=True)
    install.add_argument("--config", type=Path, required=True)
    install.add_argument("--config-sha256", required=True)
    install.add_argument("--prepared-migration", type=Path, required=True)
    install.add_argument("--artifact-sha256", required=True)
    install.add_argument("--binding", type=Path, required=True)
    install.add_argument("--binding-sha256", required=True)
    install.add_argument("--approve-digest", required=True)
    args = parser.parse_args()
    try:
        status = asyncio.run(
            _tables_install(args) if args.command == "tables-install" else _run(args)
        )
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(1, f"batten: {error}\n")
    raise SystemExit(status)
