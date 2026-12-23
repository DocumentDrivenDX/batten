"""The prepared worker runs under Node's permission model, like a hook."""

from __future__ import annotations

import shutil
import socket
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
from batten.nodehook import _node
from batten.umf_postgres.local.app_worker import AppWorkerPostgres
from batten.umf_postgres.local.prepared import PreparedCommand

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="needs a Node executable"
)

COMMAND = PreparedCommand(
    "0" * 64,
    {"format": "umf.app.local-postgres/1", "records": [], "operations": []},
)

WORKER = """
import { readFileSync } from "node:fs";
const out = {};
try { out.read = readFileSync(process.argv[2], "utf8"); } catch (e) { out.read = e.code; }
try { await fetch(process.argv[3]); out.fetch = "connected"; } catch (e) { out.fetch = "blocked"; }
process.stdout.write(JSON.stringify(out));
"""


def provider(bundle: Path, **options: Any) -> AppWorkerPostgres:
    bundle.mkdir()
    worker, source = bundle / "worker.mjs", bundle / "application.umf.json"
    worker.write_text(WORKER)
    source.write_text("{}")
    return AppWorkerPostgres(bundle, COMMAND, worker, source, **options)


def test_the_worker_cannot_read_outside_the_bundle_or_reach_the_network(
    tmp_path: Path,
) -> None:
    if _node.locate(None, allow_ungated_network=True).version[0] < 25:
        pytest.skip("this Node does not gate the network")
    secret = tmp_path / "secret.txt"
    secret.write_text("hunter2")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    hits: list[int] = []

    def accept() -> None:
        listener.accept()
        hits.append(1)

    threading.Thread(target=accept, daemon=True).start()
    app = provider(tmp_path / "bundle")
    done = subprocess.run(
        [*app._argv(), str(secret), f"http://127.0.0.1:{listener.getsockname()[1]}/"],
        capture_output=True,
        check=True,
        timeout=20,
        env={},
        cwd=app.worker.parent,
    )
    listener.close()
    assert b"hunter2" not in done.stdout
    assert b"ERR_ACCESS_DENIED" in done.stdout
    assert b'"fetch":"blocked"' in done.stdout
    assert hits == []


def test_a_node_that_does_not_gate_the_network_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_node, "_version", lambda _: (22, 13, 0))
    with pytest.raises(ValueError, match="Node 25"):
        provider(tmp_path / "bundle")
    assert (
        provider(tmp_path / "again", allow_ungated_network=True).node.version[0] == 22
    )


def test_an_old_node_is_refused_even_with_the_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_node, "_version", lambda _: (22, 12, 0))
    with pytest.raises(ValueError, match="22.13"):
        provider(tmp_path / "bundle", allow_ungated_network=True)


def test_a_comma_in_a_path_is_refused(tmp_path: Path) -> None:
    app = provider(tmp_path / "bundle", allow_ungated_network=True)
    app.source = tmp_path / "a,b.json"
    with pytest.raises(ValueError, match="comma"):
        app._argv()


def test_a_bundle_under_a_symlinked_directory_runs(tmp_path: Path) -> None:
    """Node checks a read against the real path; macOS's temp directory is a symlink."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    app = provider(link / "bundle", allow_ungated_network=True)
    done = subprocess.run(
        [*app._argv(), str(app.source), "http://127.0.0.1:9/"],
        capture_output=True,
        check=False,
        timeout=20,
        env={},
        cwd=app.worker.parent,
    )
    assert done.returncode == 0, done.stderr.decode()
    assert b'"read":"{}"' in done.stdout
