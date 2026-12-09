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
        or target.startswith("approval_desk.")
    ):
        destination = owner(target)
        if current != "tools" and destination != current:
            if destination not in ROOTS[current]:
                raise ValueError(f"{source}: forbidden import {target}")
            if any(p.startswith("_") for p in target.split(".")) or symbol.startswith(
                "_"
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
                    "batten.hosting.databricks._deployment",
                    "importlib.metadata",
                    "version",
                ),
                # The operator's `databricks` CLI for bundle deploys: an argument list, no
                # shell, no application input in it (reviewed with the platform CLI).
                ("batten.hosting.databricks._bundle", "subprocess", "run"),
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


DEPLOYMENT_ENTRY_POINTS = {
    "batten.hosting.databricks.__main__",
    "batten.hosting.databricks._permissions_cli",
    "batten.hosting.databricks.approval",
    "batten.hosting.databricks._relational",
    "batten.hosting.databricks._platform_cli",
    "batten.hosting.databricks._receipts_cli",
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
    # Databricks supplies explicit operator inputs to its deployment entry point.
    deployment_inputs = {
        node.value
        for node in ast.walk(tree)
        if name in DEPLOYMENT_ENTRY_POINTS
        and isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and ast.unparse(node.value) == "os.environ"
        and isinstance(node.slice, ast.Constant)
        and node.slice.value
        in {
            "BATTEN_ENVIRONMENT_SHA256",
            "BATTEN_POSTGRES_RESOURCE",
            "BATTEN_PROVISION_DATABASE_URL",
            "BATTEN_DATABASE_URL",
            "BATTEN_APP_ORIGIN",
            "BATTEN_AUDIT_DIRECTORY",
            "BATTEN_LEDGER_KEY",
            "BATTEN_MANIFEST_AUTHORS",
            "BATTEN_IDENTITY_VERIFICATION",
            "DATABRICKS_HOST",
            "DATABRICKS_APP_PORT",
            "DATABRICKS_CLIENT_ID",
            "ENDPOINT_NAME",
            "PGHOST",
            "PGPORT",
            "PGDATABASE",
            "PGUSER",
            "PGPASSWORD",
            "BATTEN_LAKEBASE_CA_FILE",
            "BATTEN_PLATFORM_DATABASE_URL",
            "BATTEN_PLATFORM_KEY",
            "DATABRICKS_CONFIG_PROFILE",
            "BATTEN_APPROVERS_FILE",
            "BATTEN_APPROVERS_SHA256",
            "BATTEN_STORE_SCHEMA",
        }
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
            ):
                raise ValueError(f"{name}: ambient configuration/path mutation")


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
