"""The Databricks bundle provider against a fake workspace."""

import asyncio
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from batten.platform import (
    Approval,
    AssetError,
    Context,
    DeploymentService,
    parse_manifest,
    parse_release,
)
from batten.platform.databricks import (
    Binding,
    BundleApi,
    BundleProvider,
    Check,
    ReadOnly,
)
from batten.platform.sqlite import SqliteLedger
from fake_workspace import FakeWorkspace

LAB = Path(__file__).resolve().parents[2] / "examples/capability-lab"
OPERATOR = json.loads((LAB / "capability-lab.operator.json").read_text())
DATA = {**OPERATOR["platform_databricks"], "release": OPERATOR["platform"]["release"]}
ROOT = f"{DATA['root_path']}/prepare-reviews"
JOB = FakeWorkspace.native(ROOT, "job", "create_review_table")
FILES = {n: t.encode() for n, t in DATA["files"].items()}
INVENTORY = {n: hashlib.sha256(b).hexdigest() for n, b in FILES.items()}
ALL = frozenset({"create", "update", "initialize"})
WHO = Context("ana", "ops", True)


def releases():
    release = parse_release(DATA["release"])
    return {release.ref.id: release}


def binding(**changes):
    return replace(
        Binding(
            DATA["root_path"],
            DATA["target"],
            "lab",
            frozenset(DATA["catalogs"]),
            DATA["outputs"],
            DATA["access_map"],
            {sha: Check(c["check"]) for sha, c in DATA["readiness"].items()},
        ),
        **changes,
    )


def world(tmp_path, audit=None, api: BundleApi | None = None):
    fake = FakeWorkspace()
    fake.tables["lab.shared.customers"] = ("id", "name")
    fake.grants = {k: frozenset(v) for k, v in DATA["grants"].items()}
    fake.on_run[JOB] = lambda: fake.tables.update({"lab.reviews.review_table": ("id",)})
    service = DeploymentService(
        BundleProvider(api or fake, binding()),
        SqliteLedger(tmp_path / "ledger.db"),
        b"k" * 32,
        "lab",
        DATA["externals"],
        audit,
    )
    return fake, service


async def apply(service, request, manifest=None, approved=ALL, files=FILES):
    manifest = manifest or parse_manifest(DATA["manifest"])
    plan = await service.plan(manifest, INVENTORY, releases())
    return await service.apply(
        manifest,
        INVENTORY,
        files,
        Approval(plan.hash, "ops", approved),
        request,
        WHO,
        releases(),
    )


async def test_deploy_runs_the_phase_and_resolves_ready(tmp_path):
    fake, service = world(tmp_path)
    receipt = await apply(service, "r1")
    manifest = parse_manifest(DATA["manifest"])
    assert receipt.status == "applied"
    assert receipt.phases == {"prepare-reviews/create_review_table": "done"}
    assert receipt.operations["prepare-reviews/create_review_table"]
    assert (await service.current(manifest)) == receipt
    assessment = await service.inspect(receipt, manifest)
    assert assessment.ready
    refs = {o.requirement: o.ref for o in assessment.outputs}
    assert all(r.startswith("ref-") for r in refs.values())
    again = await service.plan(manifest, INVENTORY, releases())
    assert [c.action for c in again.changes] == ["none"] and not again.changes[0].phases


async def test_a_phase_is_never_implied_by_create_and_update(tmp_path):
    fake, service = world(tmp_path)
    with pytest.raises(AssetError, match="asset_denied"):
        await apply(service, "r1", approved=frozenset({"create", "update"}))
    assert fake.log == []  # refused before the first native call


async def test_a_failed_phase_leaves_it_pending_and_a_new_apply_finishes_it(tmp_path):
    fake, service = world(tmp_path)
    fake.run_results[JOB] = "failed"
    with pytest.raises(AssetError, match="deployment_unsettled"):
        await apply(service, "r1")
    manifest = parse_manifest(DATA["manifest"])
    stuck = await service.current(manifest)
    assert stuck is not None and stuck.status == "unsettled"
    assert stuck.phases == {"prepare-reviews/create_review_table": "pending"}
    plan = await service.plan(manifest, INVENTORY, releases())
    assert plan.changes[0].action == "none" and plan.changes[0].phases
    fake.run_results.clear()
    done = await apply(service, "r2")
    assert done.status == "applied" and fake.tables["lab.reviews.review_table"]
    assert fake.log.count("deploy /Workspace/Shared/.batten/lab/prepare-reviews") == 1


async def test_a_lost_acknowledgement_recovers_by_observation(tmp_path):
    fake, service = world(tmp_path)
    fake.fail_deploy_after_effect = True
    with pytest.raises(AssetError, match="deployment_unsettled"):
        await apply(service, "r1")
    fake.fail_deploy_after_effect = False
    manifest = parse_manifest(DATA["manifest"])
    stuck = await service.current(manifest)
    assert stuck is not None and stuck.status == "unsettled"
    # The marker was never written, so reconciliation sees an unmarked tree: not applied.
    recovered = await service.recover(stuck, manifest, WHO)
    assert recovered.status == "unsettled" and recovered.previous == stuck.receipt_id
    done = await apply(service, "r2")
    assert done.status == "applied"


async def test_drift_makes_the_plan_an_update(tmp_path):
    fake, service = world(tmp_path)
    await apply(service, "r1")
    manifest = parse_manifest(DATA["manifest"])
    fake.edit_job(JOB)  # edited in the console
    plan = await service.plan(manifest, INVENTORY, releases())
    assert plan.changes[0].action == "update"


async def test_a_deleted_resource_makes_the_plan_an_update(tmp_path):
    fake, service = world(tmp_path)
    await apply(service, "r1")
    fake.delete(FakeWorkspace.native(ROOT, "schema", "reviews"))
    plan = await service.plan(parse_manifest(DATA["manifest"]), INVENTORY, releases())
    assert plan.changes[0].action == "update"


async def test_the_plan_never_deletes_and_the_api_has_no_delete_path():
    from batten.platform import Change, databricks

    surface = {
        n
        for n in dir(BundleApi) + dir(databricks.BundleProvider)
        if not n.startswith("_")
    }
    assert not {n for n in surface if "delete" in n or "destroy" in n or "remove" in n}
    assert Change("p", "none", "d").action in {"create", "update", "none"}


async def test_the_application_side_service_cannot_apply(tmp_path):
    fake, _ = world(tmp_path)
    provider = BundleProvider(ReadOnly(fake), binding())
    with pytest.raises(AssetError, match="asset_denied"):
        await provider.deploy("prepare-reviews", "d", FILES)
    assert fake.log == [] and not fake.live and not fake.markers


async def test_a_receipt_without_the_later_fields_keeps_its_body():
    from batten.platform import Receipt

    old = Receipt("", "op", "", "m", "p", "x", "e", "applied", {}, {}, "a", "b")
    assert "operations" not in old.body() and "phases" not in old.body()
    assert replace(old, phases={"p/q": "done"}).body()["phases"] == {"p/q": "done"}


@pytest.mark.parametrize(
    "entry",
    [
        {"resources": {"tables": {"t": {}}}},
        {"resources": {"jobs": {}}, "artifacts": {"a": {"build": "make"}}},
        {"resources": {"jobs": {"j": {"tasks": [{"scripts": {}}]}}}},
        {"variables": {"v": {"lookup": {"alert": "x"}}}},
        {"experimental": {}},
    ],
)
async def test_unsupported_bundle_content_is_refused_before_effects(tmp_path, entry):
    fake, service = world(tmp_path)
    body = json.dumps(entry).encode()
    manifest = json.loads(json.dumps(DATA["manifest"]))
    digest = hashlib.sha256(body).hexdigest()
    package = manifest["packages"][0]
    package["entry"]["sha256"] = package["sources"][0]["sha256"] = digest
    inventory = {"reviews/databricks.yml": digest}
    parsed = parse_manifest(manifest)
    plan = await service.plan(parsed, inventory, releases())
    with pytest.raises(AssetError, match="asset_unsupported"):
        await service.apply(
            parsed,
            inventory,
            {"reviews/databricks.yml": body},
            Approval(plan.hash, "ops", ALL),
            "r1",
            WHO,
            releases(),
        )
    assert fake.log == []


async def test_a_predicate_the_operator_did_not_map_is_unsupported(tmp_path):
    fake, _ = world(tmp_path)
    service = DeploymentService(
        BundleProvider(fake, binding(readiness={})),
        SqliteLedger(tmp_path / "l.db"),
        b"k" * 32,
        "lab",
        DATA["externals"],
    )
    with pytest.raises(AssetError, match="asset_unsupported"):
        await service.plan(parse_manifest(DATA["manifest"]), INVENTORY, releases())


async def test_a_revoked_grant_denies_and_a_missing_table_is_not_ready(tmp_path):
    fake, service = world(tmp_path)
    receipt = await apply(service, "r1")
    manifest = parse_manifest(DATA["manifest"])
    fake.grants["lab.reviews.review_table"] = frozenset({"SELECT"})
    states = {
        o.requirement: o.state
        for o in (await service.inspect(receipt, manifest)).outputs
    }
    assert states["review-table"] == "denied" and states["customer-table"] == "ready"
    del fake.tables["lab.shared.customers"]
    states = {
        o.requirement: o.state
        for o in (await service.inspect(receipt, manifest)).outputs
    }
    assert states["customer-table"] == "not_ready"


async def test_a_securable_outside_the_catalog_allow_list_is_denied(tmp_path):
    fake, _ = world(tmp_path)
    provider = BundleProvider(fake, binding(catalogs=frozenset({"other"})))
    with pytest.raises(AssetError, match="asset_denied"):
        await provider.permits("uc:table:lab.shared.customers", ("read",))


async def test_audit_frames_carry_no_native_ids_hosts_or_content(tmp_path):
    frames = []

    async def audit(name, fields):
        frames.append((name, dict(fields)))

    fake, service = world(tmp_path, audit)
    await apply(service, "r1")
    names = [n for n, _ in frames]
    assert {"platform:plan", "platform:apply", "platform:phase"} <= set(names)
    text = json.dumps(frames)
    for secret in (JOB, "lab.reviews", "Workspace", "create review table", "uc:table"):
        assert secret not in text


async def test_two_operators_with_one_request_id_run_the_effects_once(tmp_path):
    fake, first = world(tmp_path)
    second = DeploymentService(
        BundleProvider(fake, binding()),
        first._ledger,
        b"k" * 32,
        "lab",
        DATA["externals"],
    )
    results = await asyncio.gather(
        apply(first, "same"), apply(second, "same"), return_exceptions=True
    )
    assert fake.log.count(f"deploy {ROOT}") == 1
    assert any(not isinstance(r, Exception) for r in results)
    for r in results:
        assert not isinstance(r, AssetError) or r.code in {
            "deployment_stale",
            "deployment_unsettled",
        }


async def test_a_lease_holder_is_alone_until_it_expires(tmp_path):
    ledger = SqliteLedger(tmp_path / "l.db")
    assert await ledger.lease("lab", "a", 60)
    assert not await ledger.lease("lab", "b", 60)
    assert await ledger.lease("lab", "a", 60)  # the holder renews
    await ledger.release("lab", "a")
    assert await ledger.lease("lab", "b", 0.01)
    await asyncio.sleep(0.05)
    assert await ledger.lease("lab", "c", 60)  # taken over after expiry
