"""The prepared Databricks runtime must import without the authoring dependencies."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ":".join(str(path) for path in sorted(ROOT.glob("packages/*/src")))

PROBE = """
import importlib
import sys

AUTHORING = {"umf_codegen", "umf_access", "umf_weft", "umf_core", "weft"}


class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in AUTHORING:
            raise ModuleNotFoundError(name)


sys.meta_path.insert(0, Block())
for module in sys.argv[1:]:
    importlib.import_module(module)
loaded = AUTHORING & {name.split(".")[0] for name in sys.modules}
assert not loaded, loaded
"""

RUNTIME_MODULES = [
    "batten.hosting.databricks.__main__",
    "batten.hosting.databricks._data_commands",
    "batten.hosting.databricks._deployment",
    "batten.hosting.databricks._stage",
    "batten.umf_postgres.local.prepared",
    "batten.umf_postgres.local.hosted_worker",
    "batten.umf_postgres.local.tables",
]


@pytest.mark.parametrize("module", RUNTIME_MODULES)
def test_runtime_module_imports_without_authoring(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", PROBE, module],
        capture_output=True,
        text=True,
        check=False,
        env={"PYTHONPATH": SOURCES},
    )
    assert result.returncode == 0, result.stderr
