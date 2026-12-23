from __future__ import annotations

import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

INI = """[pytest]
markers =
    workspace: runs against the Databricks dev workspace
    integration: runs against a PostgreSQL server
asyncio_mode = auto
asyncio_default_fixture_loop_scope = function
pythonpath = stubs packages/batten-storage/src packages/batten/src packages/batten-local/src packages/batten-tether/src examples/approval-desk/src tests/stores
"""

STORE_TESTS = [
    f"tests/stores/test_{name}.py"
    for name in (
        "message_store",
        "notify_store",
        "realtime_store",
        "vector_store",
        "binding_store",
        "platform_ledger",
        "concurrency",
        "audit_store",
        "model_spend",
    )
]
NEEDS_PROVISIONER = (
    "tests/stores/test_vector_store.py"
    "::test_an_installed_vector_store_gains_keyword_search"
)
STUB = (
    "def {name}(*args, **kwargs):\n    raise RuntimeError('no local server in a job')\n"
)


def main() -> int:
    volume = Path(sys.argv[1])
    work = Path(tempfile.mkdtemp(prefix="batten-job-"))
    with tarfile.open(volume / "sources.tar.gz") as archive:
        archive.extractall(work, filter="data")
    (work / "pytest.ini").write_text(INI)
    stub = work / "stubs" / "pgserver"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text(STUB.format(name="get_server"))
    (stub / "utils.py").write_text(STUB.format(name="process_is_running"))
    (stub / "postgres_server.py").write_text(
        "class PostgresServer:\n    pass\n\n\n" + STUB.format(name="get_server")
    )
    config = json.loads((volume / "config.json").read_text())
    from databricks.sdk import WorkspaceClient

    client = WorkspaceClient()
    bearer = client.config.authenticate()["Authorization"].removeprefix("Bearer ")
    bundle = Path("/etc/ssl/certs/ca-certificates.crt")
    config |= {"sslrootcert": str(bundle)} if bundle.exists() else {}
    config |= {"workspace_url": client.config.host, "token": bearer}
    (work / "config.json").write_text(json.dumps(config))
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-c",
        str(work / "pytest.ini"),
        "--rootdir",
        str(work),
        "-p",
        "workspace_fixtures",
        "-m",
        "workspace or integration",
        "tests/stores/test_workspace.py",
        "tests/relational/test_workspace_tables.py",
        "tests/stores/test_workspace_apps.py",
        *STORE_TESTS,
        "--deselect",
        NEEDS_PROVISIONER,
        "-q",
        "-s",
        "-p",
        "no:cacheprovider",
        "--workspace-config",
        str(work / "config.json"),
        *sys.argv[2:],
    ]
    return subprocess.run(command, cwd=work).returncode


if __name__ == "__main__":
    code = main()
    if code:
        raise SystemExit(code)
