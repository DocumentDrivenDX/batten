"""A bundled app's hook modules and capability settings (CONTRACT-015, SD-007 §2)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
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
    bundle_storage,
)
from batten.hosting.local._observations import LocalObservations
from batten.nodehook._node import locate

# The worker decides who may call it; an action that declares nothing is refused.
POLICY = {"kind": "policy", "profile": "p", "resources": []}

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


def _gates_network() -> bool:
    try:
        return locate(None).gates_network
    except ValueError:
        return False


UNGATED = (
    not _gates_network()
)  # Node before 25: tests opt in, as local development does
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


@pytest.mark.parametrize("name", ["model", "browser"])
def test_capabilities_the_bundled_host_cannot_bind_are_refused(name: str) -> None:
    files = {"capabilities.json": json.dumps({name: []}).encode()}
    with pytest.raises(
        ValueError, match=f"cannot bind declared capabilities yet: {name}"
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
    hooks = extras.write_hooks(root, allow_ungated_network=UNGATED)
    data = tmp_path / "data"
    stores = bundle_storage(data, extras.resources())
    await stores.create()
    storage = stores.binding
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
    await stores.prepare()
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
        await stores.aclose()
        await observations.aclose()


@pytest.mark.parametrize("outcome", ["succeeded", "unavailable"])
async def test_a_store_a_hook_opened_is_closed_when_the_hook_ends(
    tmp_path: Path, outcome: str
) -> None:
    """The bundled provider allows 16 open stores, so a leak fails the 17th call and every
    storage call on the host after it."""

    async def save(call: OperationCall, context: Any, proceed: Any) -> OperationOutcome:
        await context.storage("notes").write(f"{call.inputs['id']}.txt", b"x")
        if outcome != "succeeded":
            raise RuntimeError("fabricated hook failure")
        return await proceed()

    extras = BundleCapabilities.read(
        {"capabilities.json": json.dumps(NOTES).encode()}, {}
    )
    stores = bundle_storage(tmp_path, extras.resources())
    await stores.create()
    assert stores.binding is not None
    people = {"ana": {"profile": {"id": "ana"}, "operations": ["snapshot", "save"]}}
    identities = LocalIdentities(people, max_sessions=4, ttl_seconds=60.0)
    observations = LocalObservations(tmp_path, ARTIFACT.id, timeout_ms=5_000)
    host = _hooked_host(
        ARTIFACT,
        (Operation("snapshot", False), Operation("save", True)),
        identities,
        observations,
        Worker(),
        extras,
        {"save": save},
        bindings([], stores.binding),
    )
    await stores.prepare()
    try:
        async with host:
            assert await host.admit(ARTIFACT)
            actor = identities.resolve(identities.login("ana"))
            assert actor is not None
            for n in range(20):
                await host.invoke_scoped(
                    OperationCall("save", {"id": f"n{n}"}, actor, f"{n:032x}")
                )
            saved = [p for p in (tmp_path / "storage").rglob("*") if p.is_file()]
            assert sum(p.read_bytes() == b"x" for p in saved) == 20
            provider = cast(Any, stores.binding.resources["notes"])
            assert not provider.scopes
    finally:
        await stores.aclose()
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
    hooks = extras.write_hooks(root, allow_ungated_network=UNGATED)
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


def storage(*names: str) -> dict[str, bytes]:
    declared = [{**NOTES["storage"][0], "resource": name} for name in names]
    return {"capabilities.json": json.dumps({"storage": declared}).encode()}


@pytest.mark.parametrize(
    "name",
    ["../../outside", "/tmp/outside", "a/b", "..", ".hidden", "", "x" * 200],
)
def test_a_storage_name_that_is_not_a_resource_name_is_refused(
    tmp_path: Path, name: str
) -> None:
    extras = BundleCapabilities.read(storage(name), {})
    with pytest.raises(ValueError, match="invalid storage"):
        extras.resources()
    assert list(tmp_path.iterdir()) == []


UNHASHABLE = [
    {**NOTES["storage"][0], "operations": [["read"]]},
    {**NOTES["storage"][0], "concurrency_domain": ["native"]},
    {**NOTES["storage"][0], "features": [["create_only"]]},
]


@pytest.mark.parametrize(
    "declared",
    [5, "notes", [5], [{"resource": "x"}], {"a": 1}, *([item] for item in UNHASHABLE)],
)
def test_a_malformed_storage_declaration_is_a_value_error(declared: object) -> None:
    files = {"capabilities.json": json.dumps({"storage": declared}).encode()}
    with pytest.raises(ValueError, match="invalid storage"):
        BundleCapabilities.read(files, {}).resources()


def test_names_that_differ_only_by_case_are_refused() -> None:
    extras = BundleCapabilities.read(storage("Notes", "notes"), {})
    with pytest.raises(ValueError, match="more than case"):
        extras.resources()


async def test_building_the_stores_touches_nothing_and_a_missing_one_is_not_recreated(
    tmp_path: Path,
) -> None:
    stores = bundle_storage(tmp_path / "data", ["notes"])
    assert not (tmp_path / "data").exists()
    with pytest.raises(ValueError, match="missing"):
        await stores.prepare()
    assert not (tmp_path / "data").exists()
    await stores.create()
    await stores.prepare()
    await stores.aclose()


def test_a_release_whose_resource_would_leave_the_store_is_refused(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "data" / "storage").mkdir(parents=True)
    (tmp_path / "data" / "storage" / "notes").symlink_to(outside)
    with pytest.raises(ValueError, match="leaves the store") as error:
        bundle_storage(tmp_path / "data", ["notes"])
    assert "notes" in str(error.value)
    assert list(outside.iterdir()) == []


def test_a_profile_with_permissions_or_notify_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = tmp_path / "ledger.db"
    profile = tmp_path / "p.json"
    profile.write_text(
        json.dumps({"permissions": {"mode": "default-allow", "ledger": str(ledger)}})
    )
    with pytest.raises(ValueError, match="not permissions or notify"):
        bindings([profile], None)
    loaded = SimpleNamespace(
        permissions=None, notify=object(), secrets=None, egress=None
    )
    monkeypatch.setattr(
        "batten.hosting.local._bundle_capabilities.load_profile", lambda _: loaded
    )
    with pytest.raises(ValueError, match="not permissions or notify"):
        bindings([profile], None)


def release(
    extra: dict[str, bytes], profile: str = "umf.app.local-postgres/1"
) -> bytes:
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [{"id": "save", "authorization": POLICY}]
                    }
                }
            }
        ],
    }).encode()
    prepared = json.dumps({
        "format": profile,
        "sourceSha256": hashlib.sha256(source).hexdigest(),
        "operations": ["save"],
    }).encode()
    members = {"prepared.json": prepared, "worker.mjs": b"w", **extra}
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {
            "id": "example.app",
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
        "prepared": {n: hashlib.sha256(d).hexdigest() for n, d in members.items()},
    }).encode()
    return archive({
        "manifest.json": manifest,
        "application.umf.json": source,
        **members,
    }).getvalue()


def test_the_databricks_host_refuses_hooks_and_capabilities_in_a_release() -> None:
    from batten.hosting.local.artifacts import prepare_release

    assert prepare_release(release({}))[1].value["operations"] == ["save"]
    directory = {"directory": {"read": ["self"]}}
    for extra, name in (
        ({"hooks/save.mjs": b"x"}, "hooks/save.mjs"),
        ({"capabilities.json": json.dumps(NOTES).encode()}, "storage"),
        ({"capabilities.json": json.dumps(directory).encode()}, "directory"),
    ):
        with pytest.raises(ValueError, match=f"does not admit .* yet: {name}$"):
            prepare_release(release(extra))


def test_a_multi_row_release_is_admitted_for_the_databricks_host() -> None:
    from batten.hosting.local.artifacts import prepare_release

    found = prepare_release(release({}, "umf.app.local-postgres/2"))
    assert found[1].value["format"] == "umf.app.local-postgres/2"
