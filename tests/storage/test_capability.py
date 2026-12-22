"""Storage wiring in `HostCapabilities`: requirements, admission, scope authority."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from batten.capabilities import HostCapabilities, StorageBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.storage import Limits, Matches, StorageError, parse_requirements
from batten.storage.local import LocalProvider, create_store, initialize

RESOURCE = {
    "interface": "batten.storage.objects/1",
    "resource": "attachments",
    "operations": ["read", "stat", "write", "list"],
    "features": ["create_only"],
    "concurrency_domain": "adapter_managed",
}


class Gate:
    def scope_active(self, scope: ExecutionScope) -> bool:
        return True


class Capture:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str, bool]] = []

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.frames.append((actor.subject, operation, status, mutation))


def scope(subject: str = "sam", application: str = "lab") -> ExecutionScope:
    return ExecutionScope(
        ArtifactRef(application, "d"), Actor(subject), "req-1", 10**9, "l"
    )


async def provider(tmp_path: Path, limits: Limits) -> LocalProvider:
    await initialize(tmp_path / "objects")
    built = create_store(tmp_path / "objects", limits)
    await built.prepare()
    return built


def caps(
    bound: LocalProvider | None, declared: Mapping[str, object] | None = None
) -> tuple[HostCapabilities, Capture]:
    capture = Capture()
    binding = None if bound is None else StorageBindingConfig({"attachments": bound})
    settings = {"storage": [declared or RESOURCE]}
    return HostCapabilities(Gate(), capture, settings, storage=binding), capture


@pytest.mark.parametrize(
    "change",
    [
        {"interface": "batten.storage.objects/2"},
        {"operations": []},
        {"operations": ["read", "read"]},
        {"operations": ["rename"]},
        {"features": ["teleport"]},
        {"concurrency_domain": "magic"},
        {"resource": "has space"},
        {"extra": 1},
    ],
)
def test_a_malformed_requirement_is_refused(change: dict[str, object]) -> None:
    with pytest.raises(StorageError) as refused:
        parse_requirements([{**RESOURCE, **change}])
    assert refused.value.code == "invalid_request"


def test_requirements_parse_once_per_resource() -> None:
    (found,) = parse_requirements([RESOURCE])
    assert found.resource == "attachments" and "write" in found.operations
    for bad in (None, "x", [RESOURCE, RESOURCE]):
        with pytest.raises(StorageError):
            parse_requirements(bad)


async def test_a_declared_resource_without_a_provider_refuses_to_start(
    tmp_path: Path, limits: Limits
) -> None:
    with pytest.raises(StorageError) as refused:
        caps(None)
    assert refused.value.code == "capability_unavailable"


async def test_admission_intersects_the_request_with_the_provider_profile(
    tmp_path: Path, limits: Limits
) -> None:
    local = await provider(tmp_path, limits)
    caps(local)
    asked_native = {**RESOURCE, "concurrency_domain": "native"}
    with pytest.raises(StorageError) as native:
        caps(local, asked_native)
    assert native.value.code == "unsupported"
    local.profile = replace(local.profile, features=frozenset({"read_range"}))
    with pytest.raises(StorageError) as missing:
        caps(local)
    assert missing.value.code == "unsupported"
    local.profile = replace(
        local.profile,
        concurrency_domain="native",
        features=frozenset({"create_only"}),
    )
    caps(local)
    await local.aclose()


async def test_a_call_outside_the_declaration_is_denied_before_the_provider(
    tmp_path: Path, limits: Limits
) -> None:
    local = await provider(tmp_path, limits)
    host, capture = caps(local)
    store = host.context(scope()).storage("attachments")
    await store.write("a.txt", b"x")
    with pytest.raises(StorageError) as undeclared_operation:
        await store.delete("a.txt")
    with pytest.raises(StorageError) as undeclared_feature:
        await store.write("a.txt", b"y", condition=Matches("v1"))
    assert undeclared_operation.value.code == "denied"
    assert undeclared_feature.value.code == "denied"
    assert undeclared_feature.value.effect == "none"
    assert (await store.stat("a.txt")).size_bytes == 1
    await local.aclose()


async def test_a_resumable_upload_belongs_to_one_person(
    tmp_path: Path, limits: Limits
) -> None:
    local = await provider(tmp_path, limits)
    declared = {
        **RESOURCE,
        "features": ["create_only", "multipart_upload", "resumable_upload"],
    }
    host, _ = caps(local, declared)
    mine = host.context(scope("sam")).storage("attachments")
    other = host.context(scope("kim")).storage("attachments")
    session = await mine.begin_upload("pending")
    with pytest.raises(StorageError) as taken:
        await other.upload_status(session.upload)
    assert taken.value.code == "denied"
    again = host.context(scope("sam")).storage("attachments")
    assert (await again.upload_status(session.upload)).state == "open"
    await local.aclose()


async def test_audit_names_the_resource_and_operation_only(
    tmp_path: Path, limits: Limits
) -> None:
    local = await provider(tmp_path, limits)
    host, capture = caps(local)
    store = host.context(scope()).storage("attachments")
    body = b"fabricated body"
    await store.write("secret/key.txt", body)
    async with store.open_read("secret/key.txt") as stream:
        [chunk async for chunk in stream]
    await store.list(limit=2)
    text = repr(capture.frames)
    for hidden in ("secret/key", body.decode(), hashlib.sha256(body).hexdigest()):
        assert hidden not in text
    assert {op for _, op, _, _ in capture.frames} == {
        "storage:write:attachments",
        "storage:read:attachments",
        "storage:list:attachments",
    }
    states = [status.split()[0] for _, _, status, _ in capture.frames]
    # One write, one list, and a read in three steps: open, one chunk, the end.
    assert states == ["started", "ok"] * 5
    await local.aclose()


async def test_the_databricks_host_prepares_providers_then_closes_them(
    tmp_path: Path, limits: Limits
) -> None:
    from batten.hosting.databricks._capabilities import DatabricksBindings
    from batten.hosting.databricks._composition import storage_lifecycle
    from batten.permissions.sqlite import SqliteEventStore

    events: list[str] = []

    class Recording(LocalProvider):
        async def prepare(self) -> None:
            events.append("prepare")

        async def aclose(self) -> None:
            events.append("close")

    bindings = DatabricksBindings(
        ledger=SqliteEventStore(tmp_path / "p.db"),
        storage=StorageBindingConfig({
            "attachments": Recording(tmp_path / "objects", limits)
        }),
    )
    async with storage_lifecycle(bindings):
        events.append("serving")
    assert events == ["prepare", "serving", "close"]
    async with storage_lifecycle(None):
        pass
