from __future__ import annotations

import json
from pathlib import Path

import pytest
from batten.capabilities.compose import LateGate
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    compose_capabilities,
)
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._ontology import ontology_binding
from batten.hosting.databricks.identity import ForwardedCredentials, TokenVault
from batten.network.egress.address import PUBLIC_ONLY
from batten.ontology import OntologyError
from batten.permissions import Ledger, PermissionsError, Policy
from stub_arras import StubArras
from test_databricks_capabilities import OPS, DurableStore, Provider
from test_databricks_jobs_deployment import Log, build, identities

LAB = Path(__file__).resolve().parents[2] / "examples/capability-lab"
SETTINGS = json.loads((LAB / "capability-lab.settings.json").read_text())["settings"]
HOST = "arras.example.test"
SAM = Actor("user:sam@example.test", session="sam-id")


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


class Public(StubArras):
    address_policy = PUBLIC_ONLY


class Open:
    def scope_active(self, scope: ExecutionScope) -> bool:
        return True


class Source:
    async def read(self, key: str) -> str | None:
        return {"arras-gateway": "gw-1"}.get(key)


def arras() -> Public:
    return Public(
        {"tok-sam": SAM.subject},
        {SAM.subject: {"shop"}},
        {SAM.subject: {"shop/place_order"}},
        person_header="x-arras-person",
        scheme="",
        gateway="gw-1",
    )


OPERATOR = {
    "host": HOST,
    "credential_header": "x-arras-person",
    "credential_scheme": "",
    "gateway_secret": "arras-gateway",
    "actions": {"place-order": "shop/place_order"},
}


async def approve(store: DurableStore) -> None:
    ledger = Ledger(store, Policy())
    for item in await ledger.pending(OPS):
        await ledger.decide(
            item.request.id,
            "approve",
            OPS,
            decision_id=f"d-{item.request.id}",
            expected_version=item.version,
        )


async def test_the_lab_ontology_features_pass_through_the_host_construction(
    tmp_path: Path,
) -> None:
    archive, directory, approval = build(
        tmp_path, None, identities(service=False), {"ontology": SETTINGS["ontology"]}
    )
    host_deployment = load(directory, archive, approval)
    vault, fake, log, store = TokenVault(), arras(), Log(), DurableStore()
    binding = ontology_binding(
        OPERATOR,
        credentials=ForwardedCredentials(vault),
        transport=fake,
        secrets=Source(),
    )
    ready = DatabricksBindings(store, ontology=binding)
    args = (host_deployment, ready, ForwardedCredentials(vault), log, Provider())
    with pytest.raises(PermissionsError, match="permission_pending"):
        await compose_capabilities(*args, LateGate())
    await approve(store)
    gate = LateGate()
    gate.bind(Open())
    built = await compose_capabilities(*args, gate)
    scope = ExecutionScope(ArtifactRef("lab", "d"), SAM, "req-1", 10**9, "l")
    onto = built.capabilities.context(scope).ontology()
    with vault.hold(SAM, "tok-sam"):
        rows = await onto.read("shop", "select id from Order", limit=2)
        receipt = await onto.invoke("place-order", {"sku": "a"}, key="k1")
    assert (rows.served_by, receipt.token) == ("memory", "tok-1")
    headers = fake.headers()
    assert headers["Authorization"] == "Bearer gw-1"
    assert headers["x-arras-person"] == "tok-sam"
    reads = [("secret:gateway:host:ontology", "resolved")] * 2
    assert [f[1:] for f in log.frames if f[1].startswith("secret:")] == reads
    before = len(fake.requests)
    with pytest.raises(OntologyError) as refused:
        await onto.read("shop", "select id from Order")
    assert refused.value.code == "permission_denied" and len(fake.requests) == before
    seen = [f for f in log.frames if f[1].startswith("ontology:")]
    assert [(f[1], f[2]) for f in seen] == [
        ("ontology:read:shop", "started"),
        ("ontology:read:shop", "ok"),
        ("ontology:invoke:place-order", "started"),
        ("ontology:invoke:place-order", "ok"),
        ("ontology:read:shop", "started"),
        ("ontology:read:shop", "permission_denied"),
    ]
    ledger = Ledger(store, Policy())
    grant = next(
        item.grant
        for item in await ledger.listing(host_deployment.artifact.id)
        if item.grant and item.request.key == "ontology/read/shop"
    )
    await ledger.revoke(grant, "stopped", OPS)
    with vault.hold(SAM, "tok-sam"), pytest.raises(OntologyError):
        await onto.read("shop", "select id from Order")
    assert [f[1:] for f in log.frames if f[1].startswith("secret:")] == reads


def test_the_host_refuses_a_transport_without_the_public_address_policy() -> None:
    class Unchecked(Public):
        address_policy = None

    unchecked = Unchecked({}, {}, {})
    with pytest.raises(ValueError, match="public-address"):
        ontology_binding(
            {"host": HOST},
            credentials=ForwardedCredentials(TokenVault()),
            transport=unchecked,
        )


def test_a_gateway_secret_needs_a_source_and_a_bad_binding_is_refused() -> None:
    vault = ForwardedCredentials(TokenVault())
    with pytest.raises(ValueError, match="secrets source"):
        ontology_binding(OPERATOR, credentials=vault, transport=arras())
    with pytest.raises(OntologyError):
        ontology_binding(
            {"host": "*.example.test"}, credentials=vault, transport=arras()
        )
