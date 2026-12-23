"""`batten-databricks platform`: plan, apply and recover platform assets from the operator's
workstation.

The deployer identity is the operator's own Databricks profile and PostgreSQL login, never
the application's service principal. Apply needs the plan hash the operator approved and the
kinds of change it permits (`initialize` is its own kind), so a changed workspace between
`plan` and `apply` is `deployment_stale`. Audit frames go to standard output as JSON lines.

Environment: `BATTEN_PLATFORM_DATABASE_URL` (the deployer's login), `BATTEN_PLATFORM_KEY`
(the receipt key, base64url), `DATABRICKS_HOST`, `DATABRICKS_CONFIG_PROFILE`."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from batten.platform import (
    Approval,
    AssetError,
    Context,
    Manifest,
    parse_manifest,
    parse_release,
)
from batten.platform.databricks import Binding, Check
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily
from batten.postgres.platform import COMPONENT
from batten.umf_postgres.local.hosted_worker import require_tls_dsn

from ._bundle import Rest, WorkspaceApi, run_cli
from ._deployment import Deployment
from ._platform import PlatformOperator, service_for

Admit = Callable[[Path, Path], Deployment]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the bearer token to another host; refuse it."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="batten-databricks platform")
    parser.add_argument("action", choices=["plan", "apply", "recover"])
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--operator", type=Path, required=True)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--initiator", required=True)
    parser.add_argument("--deployer", required=True)
    parser.add_argument("--request-id")
    parser.add_argument("--approve-plan")
    parser.add_argument("--approve", default="create,update")
    parser.add_argument("--approver")
    return parser.parse_args(argv)


def operator_from(
    path: Path, key: bytes, sources: Mapping[str, bytes], rest: Rest, profile: str
) -> PlatformOperator:
    """The operator file: `binding` (the typed fields), `externals` and `releases`."""
    doc = json.loads(path.read_text())
    given = doc["binding"]
    binding = Binding(
        given["root_path"],
        given["target"],
        given["environment"],
        frozenset(given["catalogs"]),
        given.get("outputs", {}),
        given.get("access_map", {}),
        {
            sha: Check(
                c["check"], tuple(c.get("columns", ())), float(c.get("max_age", 0))
            )
            for sha, c in given.get("readiness", {}).items()
        },
    )
    releases = [parse_release(r) for r in doc.get("releases", [])]
    return PlatformOperator(
        WorkspaceApi(rest, profile=profile),
        binding,
        key,
        {name: hashlib.sha256(body).hexdigest() for name, body in sources.items()},
        {r.ref.id: r for r in releases},
        doc.get("externals", {}),
    )


def read_sources(directory: Path, manifest: Manifest) -> dict[str, bytes]:
    """The declared source files, by inventory id, from `directory`."""
    ids = {s.id for p in manifest.packages for s in p.sources}
    return {name: (directory / name).read_bytes() for name in sorted(ids)}


def rest_over_cli(host: str, profile: str) -> Rest:
    """HTTPS to the workspace with a token from the operator's own CLI login. Redirects are
    refused, so the token only ever goes to the configured host (as `_workspace_me` does)."""
    if not host.startswith("https://"):
        raise ValueError("DATABRICKS_HOST must be an https URL")

    def token() -> str:
        out = run_cli(
            ["databricks", "auth", "token", "--profile", profile, "--output", "json"],
            Path.cwd(),
        )
        return str(json.loads(out)["access_token"])

    def call(
        method: str, path: str, data: Mapping[str, Any] | None
    ) -> Mapping[str, Any]:
        url, body = host.rstrip("/") + path, None
        if data and method == "GET":
            url += "?" + urllib.parse.urlencode(data)
        elif data:
            body = json.dumps(data).encode()
        request = urllib.request.Request(url, data=body, method=method)
        request.add_header("Authorization", "Bearer " + token())
        request.add_header("Content-Type", "application/json")
        try:
            with _OPENER.open(request, timeout=60) as reply:
                raw = reply.read(8 * 1024 * 1024)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise LookupError(path) from None
            raise OSError(f"workspace call failed: {error.code}") from None
        result: Mapping[str, Any] = json.loads(raw) if raw else {}
        return result

    return call


async def audit(frame: str, fields: Mapping[str, str]) -> None:
    print(json.dumps({"frame": frame, **fields}, sort_keys=True))


async def run(args: argparse.Namespace, admitted: Deployment) -> dict[str, object]:
    declared = admitted.settings.get("platform_assets")
    plan = admitted.stores
    if declared is None or plan is None or "platform" not in plan.components:
        raise ValueError("deployment declares no platform assets or no platform store")
    manifest = parse_manifest(declared)
    key = base64.urlsafe_b64decode(os.environ["BATTEN_PLATFORM_KEY"] + "==")
    profile = os.environ["DATABRICKS_CONFIG_PROFILE"]
    sources = read_sources(args.sources, manifest)
    operator = operator_from(
        args.operator,
        key,
        sources,
        rest_over_cli(os.environ["DATABRICKS_HOST"], profile),
        profile,
    )
    source = ConnectionSource(
        SourceSettings(
            conninfo=require_tls_dsn(os.environ["BATTEN_PLATFORM_DATABASE_URL"]),
            schema=plan.schema,
        )
    )
    try:
        await source.prepare([COMPONENT])
        service = service_for(
            operator,
            StoreFamily(source, admitted.artifact.id),
            read_only=False,
            audit=audit,
        )
        who = Context(args.initiator, args.deployer, args.action != "plan")
        planned = await service.plan(manifest, operator.inventory, operator.releases)
        if args.action == "plan":
            changes = [[c.package, c.action, list(c.phases)] for c in planned.changes]
            return {"plan": planned.hash, "changes": changes}
        if args.action == "recover":
            last = await service.current(manifest)
            if last is None:
                raise ValueError("nothing to recover")
            done = await service.recover(last, manifest, who)
        else:
            if not args.approve_plan or not args.request_id or not args.approver:
                raise ValueError(
                    "apply needs --approve-plan, --approver and --request-id"
                )
            done = await service.apply(
                manifest,
                operator.inventory,
                sources,
                Approval(
                    args.approve_plan, args.approver, frozenset(args.approve.split(","))
                ),
                args.request_id,
                who,
                operator.releases,
            )
        return {
            "receipt": done.receipt_id,
            "status": done.status,
            "phases": dict(done.phases),
        }
    finally:
        await source.aclose()


def platform_command(argv: list[str], admit: Admit) -> int:
    args = arguments(argv)
    try:
        result = asyncio.run(run(args, admit(args.bundle, args.deployment)))
        print(json.dumps(result, sort_keys=True))
        return 0
    except AssetError as error:
        print(f"platform refused: {error.code}", file=sys.stderr)
        return 2
    except (KeyError, OSError, ValueError) as error:
        print(f"platform refused: {error}", file=sys.stderr)
        return 2
