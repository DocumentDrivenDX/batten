"""Platform assets on the deployed Databricks host: the stores binding must list `platform`,
the host reads the operator's receipt from the ledger and cannot apply. A fake workspace
stands in for Databricks; nothing here ran against one."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import DatabricksBindings, check_bindings
from batten.hosting.databricks._platform import (
    PlatformOperator,
    platform_binding,
    service_for,
)
from batten.platform import Approval, AssetError, Context, parse_manifest, parse_release
from batten.platform.databricks import Binding, Check
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily
from fake_workspace import FakeWorkspace
from pgsupport import SCHEMA
from test_databricks_capabilities import deploy

LAB = Path(__file__).resolve().parents[2] / "examples/capability-lab"
OPERATOR = json.loads((LAB / "capability-lab.operator.json").read_text())
DATA = {**OPERATOR["platform_databricks"], "release": OPERATOR["platform"]["release"]}
FILES = {n: t.encode() for n, t in DATA["files"].items()}
INVENTORY = {n: hashlib.sha256(b).hexdigest() for n, b in FILES.items()}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def stores(*components: str) -> dict[str, object]:
    return {
        "schema": "batten_store",
        "components": list(components),
        "sharesApplicationData": True,
    }


def declared(*components: str) -> dict[str, object]:
    return {
        "platform_assets": DATA["manifest"],
        "stores": stores(*components),
    }


def operator(fake: FakeWorkspace) -> PlatformOperator:
    given = DATA
    binding = Binding(
        given["root_path"],
        given["target"],
        "lab",
        frozenset(given["catalogs"]),
        given["outputs"],
        given["access_map"],
        {sha: Check(c["check"]) for sha, c in given["readiness"].items()},
    )
    release = parse_release(DATA["release"])
    return PlatformOperator(
        fake,
        binding,
        b"k" * 32,
        INVENTORY,
        {release.ref.id: release},
        DATA["externals"],
    )


def test_platform_assets_are_admitted_only_with_the_platform_component(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, declared("permissions", "platform"))
    assert "platform_assets" in deployment.settings
    check_bindings(deployment, DatabricksBindings())
    other = tmp_path / "other"
    other.mkdir()
    refused = deploy(other, declared("permissions"))
    with pytest.raises(ValueError, match="platform"):
        check_bindings(refused, DatabricksBindings())


def test_a_short_receipt_key_is_refused() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        PlatformOperator(FakeWorkspace(), operator(FakeWorkspace()).binding, b"k", {})


@pytest.mark.integration
async def test_the_host_reads_the_operators_receipt_and_cannot_apply(
    tmp_path: Path, store_database: str
) -> None:
    fake = FakeWorkspace()
    fake.tables["lab.shared.customers"] = ("id",)
    fake.grants = {k: frozenset(v) for k, v in DATA["grants"].items()}
    root = f"{DATA['root_path']}/prepare-reviews"
    job = FakeWorkspace.native(root, "job", "create_review_table")
    fake.on_run[job] = lambda: fake.tables.update({"lab.reviews.review_table": ("id",)})
    given = operator(fake)
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
    try:
        family = StoreFamily(source, "example.app")
        with pytest.raises(ValueError, match="run the operator apply"):
            await platform_binding(DATA["manifest"], given, family)
        manifest = parse_manifest(DATA["manifest"])
        deployer = service_for(given, family, read_only=False)
        plan = await deployer.plan(manifest, INVENTORY, given.releases)
        await deployer.apply(
            manifest,
            INVENTORY,
            FILES,
            Approval(plan.hash, "ops", frozenset({"create", "update", "initialize"})),
            "req-1",
            Context("ana", "ops", True),
            given.releases,
        )
        binding = await platform_binding(DATA["manifest"], given, family)
        assert (await binding.service.inspect(binding.receipt, manifest)).ready
        with pytest.raises(AssetError, match="asset_denied"):
            await binding.service.provider.deploy("prepare-reviews", "d", FILES)
    finally:
        await source.aclose()
