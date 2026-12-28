"""Compose the prepared Note/Task runtime under the catalog Databricks Apps gate."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import uvicorn
from batten.contracts import Actor
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks.identity import (
    DatabricksPersonIdentities,
    TokenVerifier,
    WorkspaceMe,
)
from batten.hosting.databricks.prepared import create_app
from batten.lintel.asgi import HostScopeIngress
from fastapi import FastAPI
from lintel.graphql import create_router
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

ROOT = Path(__file__).resolve().parent
OPERATIONS = (
    "notes.read",
    "records.note",
    "records.task",
    "notes.page",
    "tasks.page",
    "tasks.join",
    "notes.update",
)


def installed_reader() -> dict[str, object]:
    return json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-I",
                str(ROOT / "verify_catalog_reader.py"),
                (ROOT / "catalog-reader-count").read_text(),
            ],
            cwd=ROOT,
        )
    )


def fixture_app() -> ModuleType:
    spec = importlib.util.spec_from_file_location("host_app", ROOT / "host_app.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("missing verified Note/Task fixture application")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


async def serve(data: Path, verifier: TokenVerifier | None = None) -> None:
    host_app = fixture_app()
    workspace_id = os.environ["FIXTURE_WORKSPACE_ID"]
    workspace_host = os.environ["FIXTURE_WORKSPACE_HOST"]
    runtime_host = os.environ["DATABRICKS_HOST"].removeprefix("https://").rstrip("/")
    if (os.environ["DATABRICKS_WORKSPACE_ID"], runtime_host) != (
        workspace_id,
        workspace_host,
    ):
        raise ValueError(
            "runtime workspace differs from the pinned qualification workspace"
        )
    user = os.environ["FIXTURE_USERNAME"]
    subject = f"user:{user}"
    person_id = f"{os.environ['FIXTURE_SUBJECT_ID']}@{workspace_id}"
    origin = os.environ["APP_ORIGIN"]
    port = int(os.environ["DATABRICKS_APP_PORT"])
    identities = DatabricksPersonIdentities(
        {subject: {"id": person_id, "email": user, "roles": ["fixture"]}},
        dict.fromkeys(OPERATIONS, frozenset({"fixture"})),
        verifier or WorkspaceMe(workspace_host, require_active=True),
        verification_ttl=0,
        platform=APPS_PLATFORM,
    )
    args = host_app.parser().parse_args([
        "--umf-artifact",
        str(ROOT / "artifacts/artifact"),
        "--umf-trust",
        str(ROOT / "host-artifact-trust.json"),
        "--target",
        str(ROOT / "artifacts/target.json"),
        "--installation-reference",
        str(data / "installation-reference.json"),
        "--prepared-api",
        str(ROOT / "prepared-api.json"),
        "--prepared-trust",
        str(ROOT / "prepared-trust.json"),
        "--database-uri",
        os.environ["FIXTURE_DATABASE_URI"],
        "--schema",
        "batten8_demo",
        "--actor-role",
        f"{subject}=batten8_actor",
        "--actor-role",
        "fixture-other=batten8_other",
        "--assets",
        str(ROOT / "assets"),
        "--port",
        str(port),
    ])
    args.authority = args.host_identity = identities
    runtime = await host_app.build_runtime(args)
    api_digest = runtime.prepared.api_digest
    installed = installed_reader()
    wheel_receipt = {
        "readerLockSha256": hashlib.sha256(
            (ROOT / "reader.lock").read_bytes()
        ).hexdigest(),
        "adminLockSha256": hashlib.sha256(
            (ROOT / "admin.lock").read_bytes()
        ).hexdigest(),
        "catalogReader": installed,
    }

    admin_program = ROOT / "catalog_admin.py"
    admin_python = os.environ["FIXTURE_ADMIN_PYTHON"]
    if admin_program.is_file():
        wheel_receipt["catalogAdmin"] = json.loads(
            subprocess.check_output(
                [admin_python, "-I", str(admin_program), "verify"], cwd=ROOT
            )
        )
        wheel_receipt["initialArtifactSha256"] = json.loads(
            (data / "migration.json").read_bytes()
        ).get("artifactSha256")

    async def actor(request: Request) -> Actor:
        return request.state.actor

    async def diagnostics(_request: Request) -> Response:
        return JSONResponse({
            "apiDigest": api_digest,
            "databaseLeases": runtime.pid_events,
            "compilerModulesAbsent": {"reader": installed["compilerModulesAbsent"]},
            "installedWheels": wheel_receipt,
        })

    async def forward(request: Request) -> Response:
        if request.headers.getlist("x-lintel-api") != [api_digest]:
            return JSONResponse({"status": "precondition_failed"}, status_code=412)
        script_args = (
            [
                str(admin_program),
                "forward",
                "--dsn",
                os.environ["FIXTURE_DATABASE_URI"],
                "--data",
                str(data),
            ]
            if admin_program.is_file()
            else [str(ROOT / "apply_forward.py")]
        )
        output = await asyncio.to_thread(
            subprocess.check_output,
            [admin_python, "-I", *script_args],
            cwd=ROOT,
        )
        return JSONResponse(json.loads(output))

    ingress = HostScopeIngress(
        runtime.host,
        api_digest=api_digest,
        resolve_actor=actor,
        max_response_bytes=8_388_608,
    )
    graphql = FastAPI()
    graphql.include_router(
        create_router(
            runtime.prepared,
            runtime.lintel_execution,
            runtime.codec,
            ingress.resolve_context,
        )
    )
    app = create_app(
        runtime.host,
        identities,
        origin=origin,
        api_digest=api_digest,
        max_body_bytes=8_388_608,
        additional_routes=(
            Route("/__fixture/forward", forward, methods=["POST"]),
            Route("/__fixture/diagnostics", diagnostics),
            Mount("/api", ingress.wrap(graphql)),
        ),
    )
    await uvicorn.Server(
        uvicorn.Config(
            app, host="0.0.0.0", port=port, proxy_headers=False, access_log=False
        )
    ).serve()


if __name__ == "__main__":
    asyncio.run(serve(Path(sys.argv[1])))
