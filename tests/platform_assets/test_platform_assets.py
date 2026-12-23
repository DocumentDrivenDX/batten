import copy
import hashlib
from pathlib import Path

import pytest
from batten.capabilities import HostCapabilities, PlatformBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.platform import (
    Approval,
    AssetError,
    Context,
    DeploymentService,
    assets,
    parse_manifest,
    parse_release,
    validate,
)
from batten.platform.local import LocalFilesProvider
from batten.platform.sqlite import SqliteLedger

FILES = {"reviews/main.sql": b"create table reviews", "reviews/seed.sql": b"insert 1"}
INVENTORY = {name: hashlib.sha256(body).hexdigest() for name, body in FILES.items()}
CONTRACT = {"id": "contract/review-table", "sha256": "a" * 64}
CUSTOMER = {"id": "contract/customer-table", "sha256": "b" * 64}
PREDICATES = {"id": "ready/exists", "sha256": "c" * 64}
TABLES = {"id": "batten.tables", "version": "1"}
ACCESS = {"profile": {"id": "ready.profile", "version": "1"}, "predicates": PREDICATES}


def release_record():
    return {
        "id": "customer-data-v3",
        "sha256": "d" * 64,
        "version": "3",
        "owner": "data-team",
        "outputs": [
            {"id": "customer-table", "interface": TABLES, "contract": CUSTOMER}
        ],
    }


def manifest_dict():
    def ref(name):
        return {"id": name, "sha256": INVENTORY[name]}

    return {
        "kind": "platform-assets",
        "requirement": "platform",
        "packages": [
            {
                "id": "prepare-reviews",
                "format": {"id": "batten.local.files", "version": "1"},
                "entry": ref("reviews/main.sql"),
                "sources": [ref("reviews/main.sql"), ref("reviews/seed.sql")],
                "outputs": [
                    {"id": "review-table", "interface": TABLES, "contract": CONTRACT}
                ],
                "depends_on": ["customer-table"],
            }
        ],
        "requirements": [
            {
                "id": "customer-table",
                "required": True,
                "interface": TABLES,
                "contract": CUSTOMER,
                "access": ["read"],
                "readiness": ACCESS,
                "source": {
                    "kind": "external",
                    "release": {"id": "customer-data-v3", "sha256": "d" * 64},
                    "output": "customer-table",
                },
            },
            {
                "id": "review-table",
                "required": True,
                "interface": TABLES,
                "contract": CONTRACT,
                "access": ["read", "write"],
                "readiness": ACCESS,
                "source": {
                    "kind": "managed",
                    "package": "prepare-reviews",
                    "output": "review-table",
                },
            },
        ],
    }


def releases():
    release = parse_release(release_record())
    return {release.ref.id: release}


def fail(code, call, *args):
    with pytest.raises(AssetError) as caught:
        call(*args)
    assert caught.value.code == code


def build(tmp_path: Path, externals=True, grants=None, key=b"k" * 32):
    root = tmp_path / "env"
    (root / "shared" / "customers").mkdir(parents=True)
    provider = LocalFilesProvider(root, grants)
    bound = {"customer-data-v3/customer-table": "shared/customers"} if externals else {}
    service = DeploymentService(
        provider, SqliteLedger(tmp_path / "ledger.db"), key, "test", bound
    )
    return root, service


async def deploy(
    service, manifest, request="r1", who=Context("ana", "ops", True), approval=None
):
    plan = await service.plan(manifest, INVENTORY, releases())
    approval = approval or Approval(plan.hash, "ops")
    return plan, await service.apply(
        manifest, INVENTORY, FILES, approval, request, who, releases()
    )


async def test_plan_apply_inspect_and_retention(tmp_path):
    root, service = build(tmp_path)
    manifest = parse_manifest(manifest_dict())
    plan = await service.plan(manifest, INVENTORY, releases())
    assert [(c.package, c.action) for c in plan.changes] == [
        ("prepare-reviews", "create")
    ]
    assert not (root / "prepare-reviews").exists()  # planning has no effects
    _, receipt = await deploy(service, manifest)
    assert (
        receipt.status == "applied"
        and (root / "prepare-reviews/reviews/main.sql").exists()
    )
    assert (receipt.initiator, receipt.deployer) == ("ana", "ops")
    again = await service.plan(manifest, INVENTORY, releases())
    assert [c.action for c in again.changes] == ["none"] and again.hash != plan.hash
    assessment = await service.inspect(receipt, manifest)
    assert assessment.ready and {o.requirement: o.ref for o in assessment.outputs} == {
        "customer-table": "shared/customers",
        "review-table": "prepare-reviews",
    }


async def test_request_identity_stale_plans_and_authority(tmp_path):
    _, service = build(tmp_path)
    manifest = parse_manifest(manifest_dict())
    plan, receipt = await deploy(service, manifest)
    same = await service.apply(
        manifest,
        INVENTORY,
        FILES,
        Approval(plan.hash, "ops"),
        "r1",
        Context("ana", "ops", True),
        releases(),
    )
    assert same.receipt_id == receipt.receipt_id  # retry returns the original
    with pytest.raises(AssetError, match="asset_invalid"):  # same request, other plan
        await service.apply(
            manifest,
            INVENTORY,
            FILES,
            Approval("0" * 64, "ops"),
            "r1",
            Context("ana", "ops", True),
            releases(),
        )
    with pytest.raises(AssetError, match="asset_denied"):
        await service.apply(
            manifest,
            INVENTORY,
            FILES,
            Approval(plan.hash, "ops"),
            "r2",
            Context("ana"),
            releases(),
        )
    with pytest.raises(AssetError, match="deployment_stale"):
        await service.apply(
            manifest,
            INVENTORY,
            FILES,
            Approval("0" * 64, "ops"),
            "r3",
            Context("ana", "ops", True),
            releases(),
        )
    changed = copy.deepcopy(manifest_dict())
    changed["packages"][0]["format"]["version"] = "2"
    with pytest.raises(AssetError, match="asset_unsupported"):
        await service.plan(parse_manifest(changed), INVENTORY, releases())


async def test_update_needs_permission_and_unchanged_is_not_rewritten(tmp_path):
    root, service = build(tmp_path)
    manifest = parse_manifest(manifest_dict())
    await deploy(service, manifest)
    (root / "prepare-reviews" / ".batten-digest").write_text('{"digest": "old"}')
    plan = await service.plan(manifest, INVENTORY, releases())
    assert plan.changes[0].action == "update"
    with pytest.raises(AssetError, match="asset_denied"):
        await service.apply(
            manifest,
            INVENTORY,
            FILES,
            Approval(plan.hash, "ops", frozenset({"create"})),
            "r2",
            Context("ana", "ops", True),
            releases(),
        )
    receipt = await service.apply(
        manifest,
        INVENTORY,
        FILES,
        Approval(plan.hash, "ops"),
        "r2",
        Context("ana", "ops", True),
        releases(),
    )
    assert receipt.status == "applied"


async def test_a_failed_native_effect_is_unsettled_and_recovers_by_observation(
    tmp_path,
):
    root, service = build(tmp_path)
    manifest = parse_manifest(manifest_dict())
    real = service.provider.deploy
    calls = []

    async def flaky(package, digest, files):
        await real(package, digest, files)
        calls.append(package)
        raise OSError("lost the acknowledgement")

    service.provider.deploy = flaky
    plan = await service.plan(manifest, INVENTORY, releases())
    with pytest.raises(AssetError, match="deployment_unsettled"):
        await service.apply(
            manifest,
            INVENTORY,
            FILES,
            Approval(plan.hash, "ops"),
            "r1",
            Context("ana", "ops", True),
            releases(),
        )
    service.provider.deploy = real
    again = await service.apply(
        manifest,
        INVENTORY,
        FILES,
        Approval(plan.hash, "ops"),
        "r1",
        Context("ana", "ops", True),
        releases(),
    )
    assert again.status == "applied" and again.previous and calls == ["prepare-reviews"]


async def test_inspection_catches_drift_denied_grants_and_forged_receipts(tmp_path):
    root, service = build(
        tmp_path,
        grants={
            "shared/customers": frozenset({"read"}),
            "prepare-reviews": frozenset({"read"}),
        },
    )
    manifest = parse_manifest(manifest_dict())
    _, receipt = await deploy(service, manifest)
    denied = await service.inspect(receipt, manifest)
    assert not denied.ready and [o.state for o in denied.outputs] == ["ready", "denied"]
    forged = type(receipt)(**{
        **receipt.__dict__,
        "packages": {"prepare-reviews": "elsewhere"},
    })
    with pytest.raises(AssetError, match="asset_invalid"):
        await service.inspect(forged, manifest)
    _, open_service = build(tmp_path / "other", key=b"z" * 32)
    with pytest.raises(AssetError, match="asset_invalid"):  # wrong key
        await open_service.inspect(receipt, manifest)
    import shutil

    shutil.rmtree(root / "prepare-reviews")
    assert not (await service.inspect(receipt, manifest)).ready


def test_validation_refuses_before_effects():
    inventory, rel = INVENTORY, releases()
    base = manifest_dict()
    assert validate(parse_manifest(base), inventory, rel) == ("prepare-reviews",)
    cases = []

    def case(code, edit, inv=None, rels=None):
        data = copy.deepcopy(base)
        edit(data)
        cases.append((
            code,
            data,
            inv if inv is not None else inventory,
            rel if rels is None else rels,
        ))

    case("asset_invalid", lambda d: d["requirements"].append(d["requirements"][0]))
    case(
        "asset_invalid", lambda d: d["requirements"][1]["source"].update(package="nope")
    )
    case(
        "asset_invalid",
        lambda d: d["requirements"][1].update(contract={"id": "x", "sha256": "e" * 64}),
    )
    case("asset_invalid", lambda d: None, inv={})
    case("dependency_unavailable", lambda d: None, rels={})
    case("asset_invalid", lambda d: d["packages"][0].update(depends_on=["ghost"]))
    case("asset_invalid", lambda d: d["requirements"][0].update(required=False))
    case(
        "ownership_conflict",
        lambda d: d["packages"].append({**d["packages"][0], "id": "second"}),
    )
    case(
        "ownership_conflict",
        lambda d: d["packages"][0].update(depends_on=["review-table"]),
    )
    for code, data, inv, rels in cases:
        with pytest.raises(AssetError) as caught:
            validate(parse_manifest(data), inv, rels)
        assert caught.value.code == code, (code, data)
    for bad in (
        "x",
        {**base, "kind": "other"},
        {**base, "requirement": ""},
        {**base, "packages": "no"},
        {**base, "requirements": [{**base["requirements"][0], "access": []}]},
        {
            **base,
            "requirements": [
                {**base["requirements"][0], "source": {"kind": "x", "output": "y"}}
            ],
        },
        {
            **base,
            "packages": [
                {**base["packages"][0], "entry": {"id": "z", "sha256": "f" * 64}}
            ],
        },
    ):
        fail("asset_invalid", parse_manifest, bad)


def scope(who="sam"):
    return ExecutionScope(ArtifactRef("a", "d"), Actor(who), "req-1", 10**9, "l")


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


async def test_admission_and_runtime_resolution(tmp_path):
    root, service = build(tmp_path)
    manifest = parse_manifest(manifest_dict())
    _, receipt = await deploy(service, manifest)
    binding = PlatformBindingConfig(service, receipt, INVENTORY, releases())
    gate, capture = Gate(), Capture()
    settings = {"platform_assets": manifest_dict()}
    caps = HostCapabilities(gate, capture, settings, platform=binding)
    client = assets(caps.context(scope()))
    assert client.requirements() == ("customer-table", "review-table")
    found = await client.resolve("review-table")
    assert found is not None and (found.ref, found.access) == (
        "prepare-reviews",
        ("read", "write"),
    )
    assert ("sam", "platform:resolve:review-table", "ok", False) in capture.frames
    fail_code = None
    import shutil

    shutil.rmtree(root / "prepare-reviews")
    with pytest.raises(AssetError) as caught:
        await client.resolve("review-table")
    fail_code = caught.value.code
    assert fail_code == "asset_not_ready" and capture.frames[-1][2] == "asset_not_ready"
    gate.live = False
    with pytest.raises(AssetError, match="asset_denied"):
        await client.resolve("customer-table")
    with pytest.raises(AssetError, match="asset_invalid"):
        gate.live = True
        await client.resolve("ghost")

    with pytest.raises(
        AssetError, match="asset_unsupported"
    ):  # declared but nothing bound
        HostCapabilities(gate, capture, settings)
    other = copy.deepcopy(manifest_dict())
    other["requirement"] = "changed"
    with pytest.raises(
        AssetError, match="asset_invalid"
    ):  # receipt is for another manifest
        HostCapabilities(gate, capture, {"platform_assets": other}, platform=binding)
    with pytest.raises(AssetError, match="capability_unavailable"):
        assets(HostCapabilities(gate, capture, {}).context(scope()))


class LosingCapture(Capture):
    def __init__(self, lose: str) -> None:
        super().__init__()
        self.lose = lose

    async def capture(self, actor, operation, invocation, status, mutation) -> None:
        if status == self.lose:
            raise RuntimeError("fabricated sink failure")
        await super().capture(actor, operation, invocation, status, mutation)


@pytest.mark.parametrize("lose", ["started", "ok"])
async def test_resolve_reports_audit_unavailable_when_capture_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lose: str
) -> None:
    _, service = build(tmp_path)
    manifest = parse_manifest(manifest_dict())
    _, receipt = await deploy(service, manifest)
    real_inspect = service.inspect
    inspects = 0

    async def counting_inspect(found_receipt, found_manifest):
        nonlocal inspects
        inspects += 1
        return await real_inspect(found_receipt, found_manifest)

    monkeypatch.setattr(service, "inspect", counting_inspect)
    binding = PlatformBindingConfig(service, receipt, INVENTORY, releases())
    caps = HostCapabilities(
        Gate(),
        LosingCapture(lose),
        {"platform_assets": manifest_dict()},
        platform=binding,
    )
    client = assets(caps.context(scope()))
    with pytest.raises(AssetError) as refused:
        await client.resolve("review-table")
    assert refused.value.code == "audit_unavailable"
    assert inspects == (0 if lose == "started" else 1)
