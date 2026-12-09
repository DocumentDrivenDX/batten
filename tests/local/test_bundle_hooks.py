"""A bundled app's hook modules and capability settings (CONTRACT-015, SD-007 §2)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest
from batten.asgi import LocalIdentities
from batten.contracts import (
    ArtifactRef,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local._app_cli import _hooked_host
from batten.hosting.local._bundle import _archive_contents
from batten.hosting.local._bundle_capabilities import (
    BundleCapabilities,
    bindings,
    storage_binding,
)
from batten.hosting.local._observations import LocalObservations

FIXTURES = Path(__file__).with_name("bundle_hooks")
ARTIFACT = ArtifactRef("app", "digest")
KEY = "0123456789abcdef0123456789abcdef"
NOTES = {
    "storage": [
        {
            "interface": "batten.storage.objects/1",
            "resource": "notes",
            "operations": ["read", "stat", "write", "list"],
            "features": ["create_only"],
            "concurrency_domain": "adapter_managed",
        }
    ]
}
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
WORKER = {
    "manifest.json": b"{}",
    "application.umf.json": b"{}",
    "prepared.json": b"{}",
    "worker.mjs": b"",
}


def archive(members: dict[str, bytes]) -> io.BytesIO:
    raw = io.BytesIO()
    with ZipFile(raw, "w") as bundle:
        for name, content in members.items():
            bundle.writestr(name, content)
    raw.seek(0)
    return raw


def test_a_prepared_bundle_may_carry_hooks_and_capability_settings() -> None:
    members = {**WORKER, "hooks/save.mjs": b"x", "capabilities.json": b"{}"}
    assert set(_archive_contents(archive(members))) == set(members)


@pytest.mark.parametrize(
    "extra",
    [
        {"hooks/../save.mjs": b"x"},
        {"hooks/save.js": b"x"},
        {"hooks/sub/save.mjs": b"x"},
        {"settings.json": b"{}"},
    ],
)
def test_other_members_are_refused(extra: dict[str, bytes]) -> None:
    with pytest.raises(ValueError, match="expected exactly"):
        _archive_contents(archive({**WORKER, **extra}))


def test_hooks_need_a_prepared_worker() -> None:
    plain = {"manifest.json": b"{}", "application.umf.json": b"{}"}
    with pytest.raises(ValueError, match="expected exactly"):
        _archive_contents(archive({**plain, "hooks/save.mjs": b"x"}))


def test_capabilities_the_bundled_host_cannot_bind_are_refused() -> None:
    files = {"capabilities.json": json.dumps({"model": []}).encode()}
    with pytest.raises(
        ValueError, match="cannot bind declared capabilities yet: model"
    ):
        BundleCapabilities.read(files, {})


class Worker:
    """Stands in for the prepared worker: records what it was asked to write."""

    def __init__(self) -> None:
        self.inputs: list[dict[str, object]] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.inputs.append(dict(call.inputs))
        return OperationOutcome("succeeded", call.key or "", {"status": "applied"})

    async def aclose(self) -> None:
        return None


@needs_node
async def test_a_bundled_hook_stores_through_its_context_and_proceeds(
    tmp_path: Path,
) -> None:
    module = (FIXTURES / "save.mjs").read_bytes()
    pins = {"hooks/save.mjs": hashlib.sha256(module).hexdigest()}
    files = {"hooks/save.mjs": module, "capabilities.json": json.dumps(NOTES).encode()}
    extras = BundleCapabilities.read(files, pins)
    root = tmp_path / "root"
    root.mkdir()
    hooks = extras.write_hooks(root)
    data = tmp_path / "data"
    storage = await storage_binding(data, extras.resources(), init=True)
    assert storage is not None
    people = {"ana": {"profile": {"id": "ana"}, "operations": ["snapshot", "save"]}}
    identities = LocalIdentities(people, max_sessions=4, ttl_seconds=60.0)
    observations = LocalObservations(data, ARTIFACT.id, timeout_ms=5_000)
    worker = Worker()
    operations = (Operation("snapshot", False), Operation("save", True))
    host = _hooked_host(
        ARTIFACT,
        operations,
        identities,
        observations,
        worker,
        extras,
        hooks,
        bindings([], storage),
    )
    for store in storage.resources.values():
        await store.prepare()
    try:
        async with host:
            assert await host.admit(ARTIFACT)
            actor = identities.resolve(identities.login("ana"))
            assert actor is not None
            call = OperationCall("save", {"id": "n1", "text": "hello"}, actor, KEY)
            outcome = await host.invoke_scoped(call)
            assert outcome.status == "succeeded", outcome
            assert worker.inputs == [{"id": "n1", "stored_at": "notes/n1.txt"}]
            stored = data / "storage" / "notes"
            assert any(
                p.is_file() and p.read_bytes() == b"hello" for p in stored.rglob("*")
            )
    finally:
        for store in storage.resources.values():
            await store.aclose()
        await observations.aclose()


@needs_node
def test_a_hook_for_an_operation_the_host_does_not_admit_refuses_start(
    tmp_path: Path,
) -> None:
    module = (FIXTURES / "save.mjs").read_bytes()
    files = {"hooks/other.mjs": module}
    extras = BundleCapabilities.read(
        files, {"hooks/other.mjs": hashlib.sha256(module).hexdigest()}
    )
    root = tmp_path / "root"
    root.mkdir()
    hooks = extras.write_hooks(root)
    people = {"ana": {"profile": {"id": "ana"}, "operations": ["snapshot"]}}
    with pytest.raises(ValueError, match="does not admit"):
        _hooked_host(
            ARTIFACT,
            (Operation("snapshot", False),),
            LocalIdentities(people, max_sessions=4, ttl_seconds=60.0),
            LocalObservations(tmp_path, ARTIFACT.id, timeout_ms=5_000),
            Worker(),
            extras,
            hooks,
            bindings([], None),
        )
