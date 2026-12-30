"""A bundled app's members and capability settings (CONTRACT-015)."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from batten.hosting.local._bundle import _archive_contents
from batten.hosting.local._bundle_capabilities import (
    BundleCapabilities,
    bundle_storage,
)

POLICY = {"kind": "policy", "profile": "p", "resources": []}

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
PREPARED = {
    "manifest.json": b"{}",
    "application.umf.json": b"{}",
    "prepared.json": b"{}",
}


def archive(members: dict[str, bytes]) -> io.BytesIO:
    raw = io.BytesIO()
    with ZipFile(raw, "w") as bundle:
        for name, content in members.items():
            bundle.writestr(name, content)
    raw.seek(0)
    return raw


def test_a_prepared_bundle_may_carry_capability_settings_and_a_page() -> None:
    page = {"app.js": b"", "app.css": b""}
    members = {**PREPARED, "capabilities.json": b"{}", **page}
    assert set(_archive_contents(archive(members))) == set(members)


@pytest.mark.parametrize(
    "extra",
    [
        {"worker.mjs": b"x"},
        {"hooks/save.mjs": b"x"},
        {"engine.py": b"x"},
        {"app.js": b"x"},
        {"settings.json": b"{}"},
    ],
)
def test_other_members_are_refused(extra: dict[str, bytes]) -> None:
    with pytest.raises(ValueError, match="expected exactly"):
        _archive_contents(archive({**PREPARED, **extra}))


@pytest.mark.parametrize("name", ["model", "browser"])
def test_capabilities_the_bundled_host_cannot_bind_are_refused(name: str) -> None:
    files = {"capabilities.json": json.dumps({name: []}).encode()}
    with pytest.raises(
        ValueError, match=f"cannot bind declared capabilities yet: {name}"
    ):
        BundleCapabilities.read(files)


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
    extras = BundleCapabilities.read(storage(name))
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
        BundleCapabilities.read(files).resources()


def test_names_that_differ_only_by_case_are_refused() -> None:
    extras = BundleCapabilities.read(storage("Notes", "notes"))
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


def release(extra: dict[str, bytes], profile: str = "umf.app.postgres/1") -> bytes:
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
    members = {"prepared.json": prepared, **extra}
    manifest = json.dumps({
        "format": "batten.bundle/3",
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


def test_the_databricks_host_refuses_code_and_capabilities_in_a_release() -> None:
    from batten.hosting.local.artifacts import prepare_release

    assert prepare_release(release({}))[1].value["operations"] == ["save"]
    directory = {"directory": {"read": ["self"]}}
    for extra, name in (
        ({"capabilities.json": json.dumps(NOTES).encode()}, "storage"),
        ({"capabilities.json": json.dumps(directory).encode()}, "directory"),
    ):
        with pytest.raises(ValueError, match=f"does not admit .* yet: {name}$"):
            prepare_release(release(extra))
