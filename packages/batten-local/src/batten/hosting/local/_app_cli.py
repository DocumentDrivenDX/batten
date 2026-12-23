"""Compose a trusted bundled application worker with the local host."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
from dataclasses import asdict, replace
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

import uvicorn
from batten.asgi import IngressDenials, LocalIdentities, OperationIngress, create_app
from batten.capabilities import Hook
from batten.capabilities.compose import CapabilityBindings, LateGate, compose
from batten.contracts import (
    Actor,
    ArtifactRef,
    Execution,
    HostConfig,
    HostServices,
    Identity,
    Observations,
    Operation,
    OperationCall,
)
from batten.entitlements import EntitlementSource
from batten.runtime import Host, create_host
from batten.umf_postgres.local.app_worker import AppWorkerPostgres
from batten.umf_postgres.local.prepared import PreparedCommand
from batten.umf_postgres.local.worker_entitlements import worker_entitlements

from ._bundle import check_application, parse_json
from ._bundle_capabilities import (
    BundleCapabilities,
    BundleStorage,
    bindings,
    bundle_storage,
)
from ._companions import (
    Companion,
    CompanionListener,
    check_operations,
    companions_of,
    serve_alongside,
)
from ._directory import actors_directory
from ._grants import Grants, action_grants, may_call, warn_refused
from ._observations import LocalObservations
from ._operations import release_operations
from ._prepared_cli import installation_sql
from ._release_entitlements import check_fixture_groups, fixture_groups
from ._server import GRACE_SECONDS, ReadyServer

# Calls a bundled app serves at once, as the plain local host does. The worker
# runs each call in its own transaction: writes serialize on the store's
# advisory lock and reads are read-only, so a second call never has to be
# refused just because the first is still running.
BUNDLED_CONCURRENCY = 4

REQUEST_BYTES = 16_384
MAX_REQUEST_BYTES = 1_048_576


def request_bytes(given: int | None) -> int:
    """The operator's request bound, or the default; refuses one out of range."""
    if given is None:
        return REQUEST_BYTES
    if not REQUEST_BYTES <= given <= MAX_REQUEST_BYTES:
        raise ValueError(
            f"--max-request-bytes must be from {REQUEST_BYTES} to {MAX_REQUEST_BYTES}"
        )
    return given


def hook_message_bytes(request: int) -> int:
    """The hook protocol's message bound for a request bound.

    The `start` message re-encodes the call's inputs as ASCII JSON. A string grows to
    at most three times its bytes in the body (a two-byte UTF-8 character becomes
    `\\uXXXX`), so four times the request bound leaves room for the envelope. Never
    below the protocol's 1 MiB default. A call that still does not fit (an
    `--operation` call has no body bound) is refused as `invalid` (`inputs_too_large`)
    before the hook starts."""
    return max(1_048_576, 4 * request)


def bundled_host(
    artifact: ArtifactRef,
    operations: tuple[Operation, ...],
    identities: Identity,
    observations: Observations,
    provider: Execution,
    entitlements: EntitlementSource | None = None,
) -> Host:
    return create_host(
        HostConfig(artifact, operations, BUNDLED_CONCURRENCY, 30.0),
        HostServices(identities, observations, provider, "owned"),
        entitlements,
    )


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _prepared(
    files: dict[str, bytes],
) -> tuple[ArtifactRef, PreparedCommand, str, BundleCapabilities, Grants]:
    manifest = cast(dict[str, Any], parse_json(files["manifest.json"].decode("utf-8")))
    if (
        set(manifest) != {"format", "application", "prepared"}
        or manifest["format"] != "batten.bundle/2"
    ):
        raise ValueError("unsupported prepared app manifest")
    pins = {
        name: _digest(value)
        for name, value in files.items()
        if name not in {"manifest.json", "application.umf.json"}
    }
    if manifest["prepared"] != pins:
        raise ValueError("bundled prepared hashes differ")
    artifact, _, doc = check_application(
        manifest["application"], files["application.umf.json"]
    )
    value = cast(dict[str, Any], parse_json(files["prepared.json"].decode("utf-8")))
    if (
        value["format"] not in {"umf.app.local-postgres/1", "umf.app.local-postgres/2"}
        or value["sourceSha256"] != artifact.digest
    ):
        raise ValueError("prepared app profile or source differs")
    declarations = doc["modules"]
    operations = [
        action["id"]
        for module in cast(list[dict[str, Any]], declarations)
        for action in module
        .get("extensions", {})
        .get("umf.actions", {})
        .get("actions", [])
    ]
    if (
        value["operations"] != operations
        or len(set(operations)) != len(operations)
        or "snapshot" in operations
    ):
        raise ValueError("prepared action inventory differs from the declaration")
    title = doc.get("title", artifact.id)
    if not isinstance(title, str):
        raise ValueError("invalid app title")
    command = PreparedCommand(_digest(files["manifest.json"]), value)
    extras = BundleCapabilities.read(files, pins)
    return artifact, command, title, extras, action_grants(doc)


async def run_bundled_app(args: argparse.Namespace, files: dict[str, bytes]) -> int:
    if "worker.mjs" not in files:
        raise ValueError("--readmit applies only to a bundle with a prepared worker")
    request = request_bytes(args.max_request_bytes)
    artifact, command, title, extras, grants = _prepared(files)
    data = (args.data or Path(".local/bundles") / artifact.digest).resolve()
    if args.init and args.readmit:
        raise ValueError(
            "--init makes a fresh store and --readmit keeps one; choose one"
        )
    if (args.init or args.readmit) and args.prepared_sha256 != command.digest:
        raise ValueError(
            "review the prepared archive and supply its manifest digest via --prepared-sha256 with --init or --readmit"
        )
    if args.prepared is not None or args.prepared_sha256 not in (None, command.digest):
        raise ValueError("prepared sidecars are unavailable for this manifest")
    with TemporaryDirectory(prefix="batten-worker-") as name:
        root = Path(name)
        for path in ("application.umf.json", "worker.mjs"):
            (root / path).write_bytes(files[path])
        _renderer(root, files, title, command)
        hooks = await asyncio.to_thread(
            extras.write_hooks,
            root,
            allow_ungated_network=args.allow_ungated_network,
            max_message_bytes=hook_message_bytes(request),
        )
        return await _run(args, artifact, command, data, root, extras, hooks, grants)


def _renderer(
    root: Path, files: dict[str, bytes], title: str, command: PreparedCommand
) -> None:
    assets = root / "web"
    assets.mkdir()
    heading = escape(title)
    body = f"<h1>{heading}</h1><p>Local app operation API</p>"
    if "app.js" in files:
        for name in ("app.js", "app.css"):
            (assets / name).write_bytes(files[name])
        definition = json.loads(files["application.umf.json"])
        for payload in definition.get("extensions", {}).values():
            if isinstance(payload, dict):
                cast(dict[str, Any], payload).pop("samples", None)
        (assets / "definition.json").write_text(
            json.dumps(definition), encoding="utf-8"
        )
        actors = [
            {k: actor[k] for k in ("id", "name", "roles")}
            for actor in command.actors.values()
        ]
        (assets / "actors.json").write_text(json.dumps(actors), encoding="utf-8")
        body = (
            '<link rel="stylesheet" href="/assets/app.css"><div id="app"></div>'
            '<script type="module" src="/assets/app.js"></script>'
        )
    (assets / "index.html").write_text(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{heading}</title>{body}',
        encoding="utf-8",
    )


def _hooked_host(
    artifact: ArtifactRef,
    operations: tuple[Operation, ...],
    identities: LocalIdentities,
    observations: LocalObservations,
    provider: Execution,
    extras: BundleCapabilities,
    hooks: dict[str, Hook],
    bound: CapabilityBindings,
    entitlements: EntitlementSource | None = None,
) -> Host:
    """The host, with the release's hooks around the worker and its declared capabilities.

    Refuses to start when a hook names an operation the host doesn't admit, or the
    declared capabilities can't be bound."""
    gate = LateGate()
    composed = compose(
        gate,
        observations,
        extras.settings,
        bound,
        provider,
        hooks,
        [operation.id for operation in operations],
    )
    host = bundled_host(
        artifact,
        operations,
        identities,
        observations,
        composed.execution,
        entitlements,
    )
    gate.bind(host)
    return host


def _listener(
    companion: Companion, host: Host, identities: LocalIdentities, scoped: bool
) -> CompanionListener:
    """A companion on the local host: its fixture identity, as a service actor, through the
    same operation route as a person's."""
    ingress = OperationIngress(host, 16_384, scoped=scoped)

    def actor() -> Actor:
        found = identities.companion(companion.principal, companion.operations)
        if found is None:
            raise ValueError(f"companion {companion.id} has no local identity")
        return found

    async def refuse(reason: str, who: Actor | None) -> None:
        await IngressDenials.shared(host).refuse(reason, who)

    return CompanionListener(companion, actor, ingress.invoke, refuse)


async def _invoke_once(
    args: argparse.Namespace,
    host: Host,
    identities: LocalIdentities,
    artifact: ArtifactRef,
) -> int:
    """`--operation`: run one call as a fixture actor, in a scope of its own, and print it."""
    inputs = parse_json(args.inputs)
    if not isinstance(inputs, dict):
        raise ValueError("operation inputs must be a JSON object")
    actor = identities.resolve(identities.login(args.actor))
    if actor is None:
        raise ValueError("local fixture identity unavailable")
    async with host:
        if not await host.admit(artifact):
            raise ValueError("bundled app admission refused")
        outcome = await host.invoke_scoped(
            OperationCall(
                args.operation,
                cast(dict[str, object], inputs),
                actor,
                args.key,
                args.phase,
                issued_at=args.issued_at,
                cursor=args.cursor,
            )
        )
    print(json.dumps(asdict(outcome), ensure_ascii=False))
    return 0 if outcome.status == "succeeded" else 1


async def _admit(
    args: argparse.Namespace,
    provider: AppWorkerPostgres,
    data: Path,
    stores: BundleStorage,
    ddl: tuple[str, ...],
) -> None:
    """Admit the release to the store: `--init` makes it, `--readmit` keeps it.

    A store this call made and could not finish is removed, so `--init` can run again."""
    if args.readmit:
        await stores.create()  # first: a failure here leaves the admitted release alone
        await provider.readmit(ddl=ddl)
    elif args.init:
        fresh = not data.exists()
        try:
            await provider.initialize(ddl=ddl)
            await stores.create()
        except BaseException:
            if fresh:
                await asyncio.to_thread(shutil.rmtree, data, True)
            raise


async def _run(
    args: argparse.Namespace,
    artifact: ArtifactRef,
    command: PreparedCommand,
    data: Path,
    root: Path,
    extras: BundleCapabilities,
    hooks: dict[str, Hook],
    grants: Grants,
) -> int:
    if not 1024 <= args.port <= 65535:
        raise ValueError("unprivileged loopback port required")
    operations = extras.entitled.apply(
        release_operations(command.value["operations"], extras.slots)
    )
    names = [operation.id for operation in operations]
    # A fixture actor may call the snapshot and the actions its roles allow, so a hook never
    # runs for anyone else. The worker checks again, and decides a policy.
    warn_refused(command.value["operations"], grants)
    check_fixture_groups(command.actors)
    people = {
        actor_id: {
            "profile": actor,
            "operations": [
                "snapshot",
                *(n for n in names if may_call(grants, n, actor["roles"])),
            ],
        }
        for actor_id, actor in command.actors.items()
    }
    if args.operation is not None and (
        args.operation not in names or args.actor not in people
    ):
        raise ValueError("explicit fixture actor and admitted operation required")
    check_operations(extras.companions, names)
    companions = companions_of(
        extras.companions, getattr(args, "companion", None) or []
    )
    for companion in companions:
        if companion.principal not in people:
            raise ValueError(
                f"companion {companion.id} needs the fixture identity {companion.principal}"
            )
    provider = AppWorkerPostgres(
        data,
        command,
        root / "worker.mjs",
        root / "application.umf.json",
        allow_ungated_network=args.allow_ungated_network,
    )
    entitlements = worker_entitlements(
        extras.entitled.settings,
        provider,
        lambda actor: fixture_groups(command.actors, actor),
    )
    # Everything that can refuse the release is built before the store is admitted to it
    # (`provider.initialize` / `readmit` record the release pin): the declared storage names,
    # the profile, the hooks and the composition. A refused release leaves the store alone.
    ddl = installation_sql(args, command) if args.init or args.readmit else ()
    stores = bundle_storage(data, extras.resources())
    bound = await asyncio.to_thread(bindings, args.profile or [], stores.binding)
    identities = LocalIdentities(people, max_sessions=128, ttl_seconds=3600.0)
    if "directory" in extras.settings:
        directory = actors_directory(command.actors, identities.revoked)
        bound = replace(bound, directory=directory)
    observations = LocalObservations(data, artifact.id, timeout_ms=30_000)
    host = _hooked_host(
        artifact,
        operations,
        identities,
        observations,
        provider,
        extras,
        hooks,
        bound,
        entitlements,
    )
    try:
        await _admit(args, provider, data, stores, ddl)
        await stores.prepare()
        if args.operation is None:
            origin = f"http://127.0.0.1:{args.port}"
            server = ReadyServer(
                uvicorn.Config(
                    create_app(
                        host,
                        identities,
                        root / "web",
                        origin=origin,
                        max_body_bytes=request_bytes(args.max_request_bytes),
                        scoped=bool(hooks),
                    ),
                    host="127.0.0.1",
                    port=args.port,
                    proxy_headers=False,
                    access_log=False,
                    timeout_graceful_shutdown=GRACE_SECONDS,
                )
            )
            listeners = [
                _listener(companion, host, identities, bool(hooks))
                for companion in companions
            ]
            await serve_alongside(server, listeners)
            return 0
        return await _invoke_once(args, host, identities, artifact)
    finally:
        await stores.aclose()
        await observations.aclose()
