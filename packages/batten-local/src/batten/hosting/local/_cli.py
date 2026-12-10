"""Single-file local app runner for the optional PostgreSQL package."""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

import uvicorn
from batten.asgi import AppListing
from batten.contracts import OperationCall
from batten.tables import TablePort

from . import LocalApplication, LocalRuntime, LocalSettings
from ._app_cli import run_bundled_app
from ._bundle import Bundle, archive_files, load_bundle, parse_json
from ._bundle_execution import BundleExecution
from ._prepared_cli import run_prepared
from ._server import ReadyServer

_SUBJECT = "local"


def _definition(bundle: Bundle, model: Path, assets: Path) -> LocalApplication:
    ids = [operation.id for operation in bundle.operations]

    def execution(tables: TablePort, subjects: object) -> BundleExecution:
        return BundleExecution(tables, bundle.operations)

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
        )
    )
    await server.serve()
    return 0


def _refuse_worker_options(args: argparse.Namespace) -> None:
    """Options that only a bundle with a prepared worker honours fail closed elsewhere."""
    for given, flag in (
        (args.profile, "--profile"),
        (args.allow_ungated_network, "--allow-ungated-network"),
    ):
        if given:
            raise ValueError(f"{flag} applies only to a bundle with a prepared worker")


async def _run(args: argparse.Namespace) -> int:
    files = archive_files(args.bundle)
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
            await runtime.initialize()
        await runtime.open()
        try:
            if args.operation is not None:
                return await _call(runtime, args, inputs)
            return await _serve(runtime)
        finally:
            await runtime.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="batten")
    run = parser.add_subparsers(dest="command", required=True).add_parser("run")
    run.add_argument("bundle", type=Path)
    run.add_argument("--data", type=Path)
    run.add_argument("--port", type=int, default=8820)
    run.add_argument(
        "--init", action="store_true", help="explicitly initialize a fresh local store"
    )
    run.add_argument(
        "--readmit",
        action="store_true",
        help="admit a new release digest on an existing store whose tables it does not change",
    )
    run.add_argument(
        "--prepared", type=Path, help="separately trusted native command artifact"
    )
    run.add_argument("--prepared-sha256")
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
    run.add_argument("--actor")
    run.add_argument("--operation")
    run.add_argument("--inputs", default="{}")
    run.add_argument("--key")
    run.add_argument("--issued-at")
    run.add_argument("--cursor")
    run.add_argument("--phase", choices=("invoke", "observe"), default="invoke")
    args = parser.parse_args()
    try:
        status = asyncio.run(_run(args))
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(1, f"batten: {error}\n")
    raise SystemExit(status)
