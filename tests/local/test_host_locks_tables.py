import ast
import importlib.metadata
import sys
from pathlib import Path

import umf_access
from batten.hosting.databricks import _lock


def imported_modules(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found - set(sys.stdlib_module_names)


def test_the_apps_lock_carries_every_distribution_that_serving_tables_imports() -> None:
    root = Path(umf_access.__file__).parent
    modules = set().union(
        *(
            imported_modules(root / name)
            for name in ("lifecycle/head.py", "unified/table_reads.py")
        )
    )
    owners = importlib.metadata.packages_distributions()
    locked = {entry["name"] for entry in _lock.load("databricks-apps")["distributions"]}
    assert {"umf_codegen", "weft"} <= modules
    missing = {
        module: owners[module]
        for module in modules
        if not {_lock.canonical(name) for name in owners[module]} <= locked
    }
    assert missing == {}
