"""The lab's platform assets on the Databricks bundle provider, over a fake workspace."""

import hashlib
import time
from pathlib import Path

from batten.capabilities import PlatformBindingConfig
from batten.platform import (
    Approval,
    Context,
    DeploymentService,
    parse_manifest,
    parse_release,
)
from batten.platform.databricks import Binding, BundleProvider, Check, ReadOnly
from batten.platform.sqlite import SqliteLedger
from fake_workspace import FakeWorkspace


def build(
    data: dict, tmp_path: Path, workspace: FakeWorkspace, *, read_only: bool = False
):
    binding = Binding(
        data["root_path"],
        data["target"],
        "lab",
        frozenset(data["catalogs"]),
        data["outputs"],
        data["access_map"],
        {sha: Check(**{"kind": c["check"]}) for sha, c in data["readiness"].items()},
    )
    api = ReadOnly(workspace) if read_only else workspace
    return BundleProvider(api, binding, clock=time.time)


async def platform(data: dict, tmp_path: Path) -> PlatformBindingConfig:
    """Deploy the lab's package as an operator would, then bind what the application sees."""
    files = {n: t.encode() for n, t in data["files"].items()}
    inventory = {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}
    workspace = FakeWorkspace()
    root = f"{data['root_path']}/prepare-reviews"
    workspace.tables["lab.shared.customers"] = ("id", "name")
    for name, privileges in data["grants"].items():
        workspace.grants[name] = frozenset(privileges)
    job = workspace.native(root, "job", "create_review_table")
    workspace.on_run[job] = lambda: workspace.tables.update({
        "lab.reviews.review_table": ("id",)
    })
    release = parse_release(data["release"])
    releases = {release.ref.id: release}
    ledger = SqliteLedger(tmp_path / "ledger.db")
    deployer = DeploymentService(
        build(data, tmp_path, workspace), ledger, b"k" * 32, "lab", data["externals"]
    )
    manifest = parse_manifest(data["manifest"])
    plan = await deployer.plan(manifest, inventory, releases)
    receipt = await deployer.apply(
        manifest,
        inventory,
        files,
        Approval(plan.hash, "ops", frozenset({"create", "update", "initialize"})),
        "lab-1",
        Context("ana", "ops", True),
        releases,
    )
    # The application's service reads the ledger and the workspace; it cannot write either.
    app = DeploymentService(
        build(data, tmp_path, workspace, read_only=True),
        ledger,
        b"k" * 32,
        "lab",
        data["externals"],
    )
    current = await app.current(manifest)
    assert current is not None and current.receipt_id == receipt.receipt_id
    return PlatformBindingConfig(app, current, inventory, releases)
