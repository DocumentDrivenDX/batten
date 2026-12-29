"""Semantic import graph and source shape checks."""

from __future__ import annotations

import ast
import io
import sys
import tokenize
from pathlib import Path

from boundary_model import ROOTS, VENDORS, exports, imports, module, owner

# The browser provider launches and watches a child process; these modules are the review.
CHROMIUM_PROCESS = frozenset({
    "batten.chromium._fixture",
    "batten.chromium._pin",
    "batten.chromium._sandbox",
    "batten.chromium._watch",
    "batten.chromium.config",
})


def edge(source: str, target: str, symbol: str) -> None:
    current = owner(source)
    if target.split(".")[0] == "praxis":
        raise ValueError(f"{source}: private host dependency")
    if (
        target.startswith("batten.")
        or target == "approval_desk"
        or target.startswith((
            "approval_desk.",
            "studio_records.",
            "examples.studio-records.",
        ))
    ):
        destination = owner(target)
        if current != "tools" and destination != current:
            if destination not in ROOTS[current]:
                raise ValueError(f"{source}: forbidden import {target}")
            inside = current == "testing" and destination == "hosting.databricks"
            if not inside and (
                any(p.startswith("_") for p in target.split("."))
                or symbol.startswith("_")
            ):
                raise ValueError(f"{source}: private export {target}.{symbol}")
    elif current != "tools":
        top = target.split(".")[0]
        if (
            top in {"importlib", "runpy", "subprocess"}
            and target != "importlib.resources"
            and (source, target, symbol)
            not in {
                ("approval_desk.deployment", "importlib.metadata", "version"),
                (
                    "batten.hosting.databricks._lock",
                    "importlib.metadata",
                    "distributions",
                ),
                (
                    "batten.hosting.databricks._lock",
                    "importlib.metadata",
                    "Distribution",
                ),
                ("batten.hosting.databricks._lock", "importlib.metadata", "FileHash"),
                (
                    "batten.hosting.databricks._lock",
                    "importlib.metadata",
                    "PackagePath",
                ),
                ("batten.hosting.databricks._lock", "importlib.util", "find_spec"),
                ("batten.hosting.databricks.apps", "runpy", "run_module"),
                ("batten.hosting.databricks.apps", "runpy", "run_path"),
                (
                    "batten.hosting.databricks._install",
                    "importlib.metadata",
                    "version",
                ),
                (
                    "batten.hosting.databricks._mcp_bridge",
                    "importlib.metadata",
                    "version",
                ),
                # The operator's `databricks` CLI for bundle deploys: an argument list, no
                # shell, no application input in it (reviewed with the platform CLI).
                ("batten.hosting.databricks._bundle", "subprocess", "run"),
                ("batten.hosting.databricks._bundle", "subprocess", "TimeoutExpired"),
            }
            and not (source in CHROMIUM_PROCESS and target == "subprocess")
            and not (
                # `node --version` once at construction; the hook process itself is
                # started by asyncio in `batten.nodehook._process` with fixed arguments.
                source == "batten.nodehook._node"
                and target == "subprocess"
                and symbol in {"run", "SubprocessError"}
            )
            and not (
                # CONTRACT-040
                source == "batten.pinned._isolation"
                and target == "subprocess"
                and symbol in {"run", "SubprocessError"}
            )
            and not (
                source == "batten.umf_postgres.local.app_worker"
                and target == "subprocess"
                and symbol in {"run", "SubprocessError"}
            )
        ):
            raise ValueError(
                f"{source}: process/loader needs an explicit reviewed boundary"
            )
        if top not in sys.stdlib_module_names and top not in VENDORS.get(
            current, set()
        ):
            raise ValueError(f"{source}: undeclared vendor {target}")
        if top in VENDORS.get(current, set()) and (
            symbol.startswith("_")
            or any(part.startswith("_") for part in target.split("."))
        ):
            raise ValueError(f"{source}: private platform API")


ENVIRONMENT_INPUTS = {
    "tests.boundaries.test_graphql_client": {"CI"},
    "tests.hosted.test_tables_install": {"BATTEN_UMF_RUNTIME"},
    "scripts.note_task_gate.catalog_apps": {
        "APP_ORIGIN",
        "DATABRICKS_APP_PORT",
        "DATABRICKS_HOST",
        "DATABRICKS_WORKSPACE_ID",
        "FIXTURE_ADMIN_PYTHON",
        "FIXTURE_DATABASE_URI",
        "FIXTURE_SUBJECT_ID",
        "FIXTURE_USERNAME",
        "FIXTURE_WORKSPACE_HOST",
        "FIXTURE_WORKSPACE_ID",
    },
    "batten.asgi._options": {"BATTEN_CORS_ORIGINS"},
    "batten.hosting.databricks.__main__": {"DATABRICKS_APP_PORT"},
    "batten.hosting.databricks.embedded": {"DATABRICKS_APP_PORT"},
    "batten.hosting.databricks._environment": {
        "BATTEN_HOST_MATERIAL",
        "BATTEN_IDENTITY_KEY",
        "BATTEN_ENVIRONMENT_SHA256",
        "BATTEN_POSTGRES_RESOURCE",
        "BATTEN_APP_ORIGIN",
        "BATTEN_AUDIT_DIRECTORY",
        "BATTEN_LEDGER_KEY",
        "BATTEN_MANIFEST_AUTHORS",
        "BATTEN_IDENTITY_VERIFICATION",
        "BATTEN_PERSON_TOKEN_SECONDS",
        "DATABRICKS_HOST",
    },
    "batten.hosting.databricks._permissions_cli": {
        "BATTEN_DATABASE_URL",
        "BATTEN_LEDGER_KEY",
    },
    "batten.hosting.databricks.approval": {
        "DATABRICKS_HOST",
        "BATTEN_IDENTITY_VERIFICATION",
        "BATTEN_APPROVERS_FILE",
        "BATTEN_APPROVERS_SHA256",
        "BATTEN_APP_ORIGIN",
        "BATTEN_AUDIT_DIRECTORY",
        "BATTEN_LEDGER_KEY",
        "BATTEN_STORE_SCHEMA",
        "DATABRICKS_APP_PORT",
    },
    "batten.hosting.databricks._relational": {
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGPASSWORD",
        "ENDPOINT_NAME",
        "DATABRICKS_CLIENT_ID",
        "BATTEN_LAKEBASE_CA_FILE",
        "BATTEN_DATABASE_URL",
        "BATTEN_PROVISION_DATABASE_URL",
        "BATTEN_PROVISION_USER",
        "BATTEN_DATABASE_CONNECTIONS",
    },
    "batten.hosting.databricks._platform_cli": {
        "BATTEN_PLATFORM_KEY",
        "DATABRICKS_CONFIG_PROFILE",
        "DATABRICKS_HOST",
        "BATTEN_PLATFORM_DATABASE_URL",
    },
    "batten.hosting.local._otlp": {
        "BATTEN_OTLP_ENDPOINT",
        "BATTEN_OTLP_HEADERS",
        "BATTEN_OTLP_PROTOCOL",
    },
    "batten.hosting.databricks._receipts_cli": {"BATTEN_PROVISION_DATABASE_URL"},
}

WHOLE_ENVIRONMENT = {
    # The launcher reads no variable by name: it forwards its own environment, whole, to
    # the fixture processes it starts.
    ("scripts.note_task_gate.catalog_apps_launcher", "os.environ"),
    # Serverless jobs start with no environment, so this module sets the variables of its
    # own closed `NAMES` list from the task's parameters, once, before anything reads them.
    ("batten.hosting.databricks._job_settings", "os.environ"),
    ("skills.helix.scripts.check-comments", "os.environ"),
    ("batten.testing._workspace", "os.environ"),
    ("batten.hosting.databricks._signin", "os.environ"),
    ("tests.local.test_batten_testing", "os.environ"),
    ("tests.hosted.test_served_tables", "os.environ"),
    ("tests.local.test_databricks_operations", "os.environ"),
    ("tests.local._databricks_process", "os.environ"),
    ("tests.local.test_batten_testing", "sys.path"),
    # ADR-023
    ("scripts.host_locks", "os.environ"),
    # ADR-024
    ("scripts.host_locks", "sys.path"),
    ("scripts.workspace_host", "sys.path"),
    # ADR-023
    ("batten.hosting.databricks._lock", "sys.path"),
    ("tests.local.test_host_locks", "sys.path"),
    # ADR-025
    ("scripts.operator_profile", "sys.path"),
    ("scripts.operator_profile", "os.environ"),
    ("scripts.probes.job_app.batten_probe_job", "os.environ"),
}


def effects(tree: ast.AST, name: str) -> None:
    aliases: dict[str, str] = {}
    for statement in ast.walk(tree):
        if isinstance(statement, ast.Import):
            aliases.update(
                (entry.asname or entry.name, entry.name) for entry in statement.names
            )
        if isinstance(statement, ast.ImportFrom) and statement.module:
            aliases.update(
                (entry.asname or entry.name, statement.module + "." + entry.name)
                for entry in statement.names
            )
    allowed_inputs = ENVIRONMENT_INPUTS.get(name, set())
    deployment_inputs = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and ast.unparse(node.value) == "os.environ"
        and isinstance(node.slice, ast.Constant)
        and node.slice.value in allowed_inputs
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and aliases.get(node.id) in {
            "os.environ",
            "os.getenv",
            "sys.path",
            "importlib.import_module",
        }:
            raise ValueError(f"{name}: aliased ambient access or loader")
        if isinstance(node, ast.Call):
            fn = ast.unparse(node.func)
            head, *tail = fn.split(".")
            fn = ".".join([aliases.get(head, head), *tail])
            if fn in {"__import__", "eval", "exec"} or fn.endswith("import_module"):
                raise ValueError(f"{name}: undeclared dynamic loader")
        if isinstance(node, ast.Attribute):
            text = ast.unparse(node)
            head, *tail = text.split(".")
            text = ".".join([aliases.get(head, head), *tail])
            if (
                text in {"sys.path", "os.environ", "os.getenv"}
                and node not in deployment_inputs
                and (name, text) not in WHOLE_ENVIRONMENT
            ):
                raise ValueError(f"{name}: ambient configuration/path mutation")


APPS_SOURCE = "batten.hosting.databricks._apps_headers"


def _text(value: str | bytes) -> str:
    return value if isinstance(value, str) else value.decode("latin-1")


def platform_headers(tree: ast.AST, name: str) -> None:
    # batten.hosting.local._companions names x-forwarded-* only to refuse a request that
    # carries it (SD-023 companion sockets), never to read platform state.
    allowed = {APPS_SOURCE, "batten.testing._proxy", "batten.hosting.local._companions"}
    if not name.startswith("batten.") or name in allowed:
        return
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, (str, bytes))
            and "x-forwarded-" in _text(node.value).lower()
        ):
            raise ValueError(f"{name}: a platform header outside the Apps source")


def cycles(graph: dict[str, set[str]]) -> None:
    visited: set[str] = set()
    active: set[str] = set()

    def visit(name: str) -> None:
        if name in active:
            raise ValueError(f"dependency cycle: {name}")
        if name in visited:
            return
        active.add(name)
        for dependency in graph.get(name, set()):
            visit(dependency)
        active.remove(name)
        visited.add(name)

    for name in graph:
        visit(name)


def suppressions(path: Path) -> None:
    for token in tokenize.generate_tokens(io.StringIO(path.read_text()).readline):
        if token.type == tokenize.COMMENT and any(
            x in token.string for x in ("noqa", "type: ignore", "pyright: ignore")
        ):
            raise ValueError(f"{path}: rule suppression")


def inspect(root: Path, paths: list[Path], inventory: dict[str, list[str]]) -> None:
    python = [p for p in paths if p.suffix == ".py"]
    trees = {module(p, root): ast.parse(p.read_text()) for p in python}
    graph: dict[str, set[str]] = {}
    for path in paths:
        maximum = 488 if "tests" in path.parts else 500
        if len(path.read_text().splitlines()) > maximum:
            raise ValueError(f"source line ceiling: {path}")
    for path in python:
        name = module(path, root)
        suppressions(path)
        tree = trees[name]
        owner(name)
        effects(tree, name)
        platform_headers(tree, name)
        graph[name] = set()
        for target, symbol in imports(tree, name, path.name == "__init__.py"):
            edge(name, target, symbol)
            dependency = target + "." + symbol
            resolved = dependency if dependency in trees else target
            if resolved in trees:
                graph[name].add(resolved)
        declared = exports(tree)
        if name.startswith("batten.") and (
            path.name == "__init__.py" or not path.stem.startswith("_")
        ):
            if declared is None or sorted(declared) != sorted(inventory.get(name, [])):
                raise ValueError(f"missing or mismatched public inventory: {name}")
    cycles(graph)
