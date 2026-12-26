from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

from batten.hosting.databricks._deployment import pin

POLICY = {"kind": "policy", "profile": "p", "resources": []}


def release_archive(
    tmp_path: Path,
    actions: tuple[dict[str, object], ...] = (
        {"id": "submit", "authorization": POLICY},
    ),
) -> Path:
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [{"extensions": {"umf.actions": {"actions": list(actions)}}}],
        "extensions": {"umf.app": {"roles": [{"id": "member"}, {"id": "worker"}]}},
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": pin("example.app", source)["sha256"],
        "operations": [action["id"] for action in actions],
    }).encode()
    worker = b"original worker"
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {**pin("example.app", source), "path": "application.umf.json"},
        "prepared": {
            "prepared.json": pin("p", prepared)["sha256"],
            "worker.mjs": pin("w", worker)["sha256"],
        },
    })
    archive = tmp_path / "app.bab"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
        bundle.writestr("prepared.json", prepared)
        bundle.writestr("worker.mjs", worker)
    for name in ("worker.mjs", "app.js", "app.css"):
        (tmp_path / name).write_bytes(f"hosted {name}".encode())
    return archive
