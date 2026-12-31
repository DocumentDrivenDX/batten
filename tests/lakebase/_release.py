from __future__ import annotations

import json
from base64 import urlsafe_b64encode
from collections.abc import Callable
from contextlib import AbstractContextManager
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Any
from zipfile import ZipFile

import pytest
from batten.contracts import Operation
from batten.hosting.databricks._deployment import pin
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.local.artifacts import with_operations
from batten.umf_postgres.signing import encode

EVERYONE = {"kind": "roles", "roles": ["member", "worker"]}
MATERIAL = b"m" * 64
SHARED = DataBinding(HOSTED, shared=True)
IDENTITY_KEY = encode("k1", bytes(32))


def without_tables(
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
    stage: Callable[[], AbstractContextManager[Any]],
) -> None:
    """Serve what `stage` yields, where a host would open its installed tables."""
    monkeypatch.setenv("BATTEN_HOST_MATERIAL", urlsafe_b64encode(MATERIAL).decode())
    monkeypatch.setattr(module, "check_execution", lambda *_: None)
    monkeypatch.setattr(module, "stage_tables", lambda *_, **__: stage())


def release_archive(
    tmp_path: Path,
    actions: tuple[dict[str, object], ...] = (
        {"id": "submit", "authorization": EVERYONE},
    ),
) -> Path:
    """A bundle of tables with the application's own operations, each one a job function."""
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "vocabularies": {"umf.tables": {"version": "0.1.0"}},
        "modules": [{"id": "app", "extensions": {"umf.tables": {"commands": []}}}],
    }).encode()
    manifest = json.dumps({
        "format": "batten.bundle/1",
        "application": {**pin("example.app", source), "path": "application.umf.json"},
    })
    plain = BytesIO()
    with ZipFile(plain, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
    names = [str(action["id"]) for action in actions]
    held = {str(a["id"]): a.get("authorization") for a in actions}
    roles = {n: g["roles"] for n, g in held.items() if isinstance(g, dict)}
    archive = tmp_path / "app.bab"
    archive.write_bytes(
        with_operations(
            plain.getvalue(), [Operation(n, True) for n in names], roles, jobs=names
        )
    )
    for name in ("app.js", "app.css"):
        (tmp_path / name).write_bytes(f"hosted {name}".encode())
    return archive
