"""Import ownership and source inventory for the common gate."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import cast

ROOTS = {
    "contracts": (),
    "entitlements": ("contracts",),
    "runtime": ("contracts", "entitlements"),
    "storage": ("contracts",),
    "storage.local": ("contracts", "storage"),
    "packaging": ("contracts",),
    "testing": (
        "contracts",
        "hosting.databricks",
        "permissions",
        "postgres",
        "postgres.permissions",
        "umf_postgres.hosted",
    ),
    "umf": ("contracts",),
    "hosting": ("contracts", "runtime"),
    "tables": ("contracts",),
    "tables.execution": ("contracts", "tables"),
    "d1": ("contracts",),
    "workers": ("contracts", "runtime"),
    "postgres": ("contracts", "umf_postgres.hosted", "hosting.signin"),
    "postgres.permissions": ("postgres", "permissions"),
    "postgres.notify": ("postgres", "notify"),
    "postgres.realtime": ("postgres", "realtime"),
    "postgres.vector": ("postgres", "vector"),
    "postgres.services": ("postgres", "services"),
    "postgres.settings": ("postgres", "settings"),
    "postgres.audit": ("postgres",),
    "postgres.identity": ("postgres", "umf_postgres.hosted"),
    "postgres.invitations": ("postgres", "invitations"),
    "postgres.model": ("postgres", "model"),
    "postgres.transfers": ("postgres", "asgi", "contracts", "storage"),
    "postgres.jobs": ("postgres", "jobs"),
    "postgres.messaging": ("postgres", "messaging"),
    "postgres.platform": ("postgres", "platform"),
    "messaging": ("contracts",),
    "truss": ("graph",),
    "lakebase": ("contracts",),
    "browser": ("contracts",),
    "executables": ("contracts",),
    "pinned": ("contracts", "executables"),
    "nodehook": ("contracts", "capabilities", "network.egress", "jobs", "storage"),
    "chromium": (
        "contracts",
        "browser",
        "capabilities",
        "network.egress",
        "network.egress.address",
    ),
    "directory": ("contracts",),
    "directory.memory": ("contracts", "directory"),
    "invitations": ("contracts",),
    "invitations.memory": ("invitations",),
    "permissions": ("contracts",),
    "permissions.sqlite": ("permissions",),
    "services": ("contracts",),
    "services.sqlite": ("services",),
    "settings": (),
    "settings.sqlite": ("settings",),
    "platform": ("contracts",),
    "platform.local": ("platform",),
    "platform.sqlite": ("platform",),
    "platform.databricks": ("platform",),
    "databricks": ("contracts", "storage", "platform"),
    "databricks.volumes": ("contracts", "storage"),
    "gateway": ("contracts",),
    "arras": ("contracts",),
    "agent": ("contracts", "model"),
    "tether": ("contracts", "agent", "entitlements", "model", "capabilities"),
    "asgi": ("contracts", "runtime", "permissions", "storage"),
    "lintel": ("contracts", "d1", "runtime"),
    "umf_postgres.hosted": ("contracts", "lakebase"),
    "umf_postgres": ("contracts", "entitlements", "tables", "umf_postgres.hosted"),
    "umf_postgres.local": (
        "contracts",
        "entitlements",
        "tables",
        "umf_postgres",
        "umf_postgres.hosted",
        "messaging",
        "nodehook",
        "postgres",
        "postgres.messaging",
    ),
    "hosting.sources": ("contracts",),
    "hosting.signin": ("secrets",),
    "hosting.invited": (
        "contracts",
        "capabilities",
        "entitlements",
        "invitations",
        "runtime",
    ),
    "hosting.databricks": (
        "hosting.invited",
        "hosting.sources",
        "contracts",
        "entitlements",
        "asgi",
        "runtime",
        "hosting.local",
        "tables",
        "tables.batch",
        "tables.execution",
        "umf_postgres",
        "umf_postgres.hosted",
        "umf_postgres.local",
        "lakebase",
        "capabilities",
        "agent",
        "model",
        "governed",
        "jobs",
        "jobs.databricks",
        "messaging",
        "network.egress",
        "network.egress.address",
        "network.egress.https",
        "ontology.arras_http",
        "permissions",
        "browser",
        "chromium",
        "postgres",
        "postgres.permissions",
        "graph",
        "tether",
        "truss",
        "postgres.notify",
        "postgres.realtime",
        "realtime",
        "postgres.vector",
        "postgres.services",
        "postgres.settings",
        "postgres.audit",
        "postgres.identity",
        "postgres.invitations",
        "invitations",
        "postgres.model",
        "postgres.transfers",
        "postgres.jobs",
        "postgres.messaging",
        "postgres.platform",
        "platform",
        "platform.databricks",
        "realtime.sse",
        "services",
        "storage",
        "databricks.volumes",
        "mcp",
        "notify",
        "secrets",
        "vector",
    ),
    "hosting.local": (
        "hosting.sources",
        "contracts",
        "entitlements",
        "runtime",
        "asgi",
        "tables",
        "tables.execution",
        "umf_postgres.local",
        "capabilities",
        "directory",
        "directory.memory",
        "secrets",
        "secrets.file",
        "secrets.databricks",
        "network.egress",
        "network.egress.address",
        "network.egress.https",
        "notify",
        "notify.memory",
        "notify.smtp",
        "notify.https",
        "jobs",
        "jobs.sqlite",
        "realtime",
        "realtime.sse",
        "permissions",
        "permissions.sqlite",
        "storage",
        "storage.local",
        "chromium",
        "nodehook",
        "lintel",
        "tether",
        "mcp",
        "hosting.invited",
        "invitations",
        "postgres",
        "postgres.audit",
        "postgres.identity",
        "postgres.invitations",
    ),
    "app.approval": ("contracts", "runtime", "tables", "asgi", "hosting.local"),
    "app.embedded": ("hosting.databricks",),
    "app.studio": (
        "contracts",
        "capabilities",
        "tables",
        "asgi",
        "hosting.local",
        "hosting.databricks",
    ),
    "mcp": ("contracts", "agent", "model"),
    "presence": ("contracts",),
    "secrets": (),
    "ontology": ("contracts",),
    "jobs": ("contracts",),
    "jobs.memory": ("jobs",),
    "jobs.sqlite": ("jobs",),
    "jobs.databricks": ("jobs",),
    "messaging.sqlite": ("messaging",),
    "messaging.codecs": ("messaging",),
    "vector": ("contracts",),
    "vector.sqlite": ("vector",),
    "model": ("contracts",),
    "model.https": ("contracts", "model", "network.egress"),
    "governed": ("contracts",),
    "governed.sqlite": ("governed",),
    "governed.databricks": ("governed", "settings"),
    "realtime": ("contracts",),
    "realtime.sse": ("contracts", "realtime"),
    "graph": ("contracts",),
    "graph.sqlite": ("graph",),
    "notify": ("contracts",),
    "notify.memory": ("notify",),
    "notify.smtp": ("notify",),
    "notify.https": ("notify", "network.egress"),
    "ontology.arras": ("contracts", "ontology"),
    "ontology.arras_http": ("contracts", "ontology", "network.egress"),
    "capabilities": (
        "contracts",
        "directory",
        "entitlements",
        "invitations",
        "executables",
        "agent",
        "secrets",
        "network.egress",
        "ontology",
        "jobs",
        "notify",
        "notify.memory",
        "graph",
        "realtime",
        "governed",
        "model",
        "vector",
        "messaging",
        "platform",
        "services",
        "permissions",
        "browser",
        "storage",
        "tables",
    ),
    "secrets.file": ("secrets",),
    "secrets.databricks": (),
    "secrets.cloudflare": (),
    "network.egress": ("contracts", "secrets"),
    "network.egress.address": ("network.egress",),
    "network.egress.https": ("network.egress", "network.egress.address"),
}
VENDORS = {
    "packaging": {"packaging"},
    "umf": {"umf_core", "umf_codegen", "umf_access"},
    "hosting": {"pydantic", "pydantic_settings"},
    "postgres": {"psycopg", "psycopg_pool"},
    "postgres.permissions": {"psycopg"},
    "truss": {"truss", "psycopg"},
    "postgres.notify": {"psycopg"},
    "postgres.realtime": {"psycopg"},
    "postgres.vector": {"psycopg"},
    "postgres.services": {"psycopg"},
    "postgres.settings": {"psycopg"},
    "postgres.audit": {"psycopg"},
    "postgres.identity": {"psycopg"},
    "postgres.invitations": {"psycopg"},
    "postgres.model": {"psycopg"},
    "postgres.transfers": {"psycopg"},
    "postgres.jobs": {"psycopg"},
    "postgres.messaging": {"psycopg"},
    "postgres.platform": {"psycopg"},
    "lakebase": {"databricks"},
    "databricks": {"databricks"},
    "gateway": {"httpx"},
    "arras": {"arras", "umf_core", "umf_access"},
    "tether": {
        "tether",
        "tether_web_api",
        "pydantic",
        "starlette",
        "fastapi",
        "psycopg",
        "psycopg_pool",
    },
    "asgi": {"starlette", "uvicorn"},
    "lintel": {"lintel", "starlette", "umf_access", "umf_access_generated_executor"},
    "umf_postgres.hosted": {"psycopg", "certifi"},
    "umf_postgres": {
        "umf_access",
        "umf_codegen",
        "umf_access_generated_executor",
        "psycopg",
    },
    "umf_postgres.local": {
        "umf_access",
        "umf_codegen",
        "umf_migration_runtime",
        "psycopg",
        "pgserver",
        "opentelemetry",
    },
    "hosting.databricks": {
        "uvicorn",
        "starlette",
        "psycopg",
        "tether",
        "databricks",
        "umf_codegen",
    },
    "hosting.invited": {"starlette"},
    "hosting.sources": {"starlette"},
    "hosting.signin": {"cryptography"},
    "hosting.local": {
        "opentelemetry",
        "grpc",
        "google",
        "uvicorn",
        "starlette",
        "lintel",
        "graphql",
        "umf_access_generated_executor",
        "tether",
    },
    "app.embedded": {"starlette"},
    "app.studio": {"starlette", "umf"},
    "mcp": {"httpx2", "mcp", "mcp_types", "starlette"},
    "presence": {"webauthn", "starlette"},
    "testing": {"trustme"},
    "realtime.sse": {"starlette"},
}


def sources(root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted({
        root / p
        for p in result.stdout.splitlines()
        if Path(p).suffix in {".py", ".js", ".mjs", ".ts"}
        and not p.startswith("experiments/")
    })


def module(path: Path, root: Path) -> str:
    relative = path.relative_to(root).as_posix()
    name = relative.split("/src/", 1)[-1].removesuffix(".py").replace("/", ".")
    return name.removesuffix(".__init__")


def owner(name: str) -> str:
    if name == "approval_desk" or name.startswith("approval_desk."):
        return "app.approval"
    if name == "examples.embedded-host.app":
        return "app.embedded"
    if name.startswith(("examples.studio-records.", "studio_records.")):
        return "app.studio"
    if not name.startswith("batten."):
        if name.startswith(("scripts.", "tests.", "docs.helix.site.", "skills.")):
            return "tools"
        raise ValueError(f"unclassified source: {name}")
    candidates = [
        key
        for key in ROOTS
        if name == "batten." + key or name.startswith("batten." + key + ".")
    ]
    if not candidates:
        raise ValueError(f"unclassified module: {name}")
    return max(candidates, key=len)


def imports(tree: ast.AST, name: str, package: bool) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    parent = name.split(".") if package else name.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.extend((entry.name, "") for entry in node.names)
        if isinstance(node, ast.ImportFrom):
            parts = parent[: len(parent) - node.level + 1] if node.level else []
            target = ".".join(parts + ([node.module] if node.module else []))
            result.extend((target, entry.name) for entry in node.names)
    return result


def exports(tree: ast.AST) -> set[str] | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            value: object = ast.literal_eval(node.value)
            if not isinstance(value, (list, tuple)) or not all(
                isinstance(x, str) for x in cast(list[object], value)
            ):
                raise ValueError("export inventory must contain literal strings")
            return set(cast(list[str], value))
    return None
