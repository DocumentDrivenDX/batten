"""Verify the installed catalog reader before starting the Note/Task application."""

import importlib.util
import runpy
import sys
from pathlib import Path

prefix = Path(sys.prefix).resolve()
for name in (
    "batten.asgi",
    "batten.lintel",
    "batten.storage",
    "batten.umf_postgres.generated_command",
    "lintel.graphql",
    "umf_access.unified.prepared_writes",
    "umf_access_generated_executor",
):
    spec = importlib.util.find_spec(name)
    assert spec and spec.origin and prefix in Path(spec.origin).resolve().parents, name
for name in ("umf_core", "umf_weft"):
    assert importlib.util.find_spec(name) is None, name

sys.argv[0] = "verify_installed.py"
runpy.run_path(sys.argv[0], run_name="__main__")
