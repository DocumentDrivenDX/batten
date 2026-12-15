"""Network egress on the deployed Databricks host, with fakes only.

The host builds `HostCapabilities` with the permission ledger as the gate; approved hosts
and secret pairing come from grants. Nothing here ran against a workspace or a network."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from batten.capabilities import SecretsBinding
from batten.capabilities.compose import LateGate
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    NoCredentials,
    check_bindings,
    compose_capabilities,
)
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._egress import egress_binding
from batten.network.egress import RawResponse
from batten.network.egress.address import PRIVATE_ALLOWED, PUBLIC_ONLY
from batten.network.egress.https import HttpsTransport
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from test_databricks_capabilities import OPS, DurableStore, Provider
from test_databricks_jobs_deployment import Log, build, identities

LAB = Path(__file__).resolve().parents[2] / "examples/capability-lab"
SETTINGS = json.loads((LAB / "capability-lab.settings.json").read_text())["settings"]
OPERATOR = json.loads((LAB / "capability-lab.operator.json").read_text())
CAPABILITIES = {
    "secrets": [SETTINGS["secrets"][0]],
    "connections": SETTINGS["connections"],
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


class Source:
    async def read(self, key: str) -> str | None:
        return OPERATOR["secrets"].get(key)


class Transport:
    """A fake of the outside world: every request succeeds and is recorded."""

    address_policy = PUBLIC_ONLY

    def __init__(self) -> None:
        self.headers: list[Mapping[str, str]] = []

    async def send(
        self,
        *,
        host: str,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_ms: int,
        max_bytes: int,
    ) -> RawResponse:
        self.headers.append(headers)
        return RawResponse(200, {}, b"ok")


OPS2 = Approver("ops2", frozenset({"operator", "secret-owner"}))


async def approve(store: DurableStore) -> None:
    """The credential key needs two approvers; the others need one."""
    ledger = Ledger(store, Policy())
    for approver in (OPS, OPS2):
        for item in await ledger.pending(approver):
            await ledger.decide(
                item.request.id,
                "approve",
                approver,
                decision_id=f"d-{approver.subject}-{item.request.id}",
                expected_version=item.version,
            )


class Open:
    def scope_active(self, scope: ExecutionScope) -> bool:
        return True


def deployment(tmp_path: Path):
    archive, directory, approval = build(
        tmp_path, None, identities(service=False), CAPABILITIES
    )
    return load(directory, archive, approval)


def bindings(store: DurableStore, transport: Transport) -> DatabricksBindings:
    return DatabricksBindings(
        store,
        secrets=SecretsBinding({"crm-api": "crm-api"}, Source()),
        egress=replace(egress_binding(), transport=transport),
    )


def test_the_host_binding_leaves_approval_to_the_ledger() -> None:
    binding = egress_binding({"timeout_ms": 2000, "response_bytes": 4096})
    assert isinstance(binding.transport, HttpsTransport)
    caps = binding.caps
    assert (caps.timeout_ms, caps.response_bytes) == (2000, 4096)
    assert caps.approved_hosts == frozenset() and not caps.secret_hosts


@pytest.mark.parametrize(
    "bad",
    [
        {"approved_hosts": ["a.example.com"]},
        {"allow_private_hosts": True},
        {"timeout_ms": 0},
        {"response_bytes": "1"},
        {"timeout_ms": True},
    ],
)
def test_no_second_approval_path_and_no_way_to_allow_private_addresses(bad) -> None:
    with pytest.raises(ValueError) as error:
        egress_binding(bad)
    assert "example.com" not in str(error.value)


async def test_the_lab_egress_features_pass_through_the_host_construction(
    tmp_path: Path,
) -> None:
    host_deployment = deployment(tmp_path)
    store, transport, log = DurableStore(), Transport(), Log()
    ready = bindings(store, transport)
    args = (host_deployment, ready, NoCredentials(), log, Provider())
    with pytest.raises(PermissionsError, match="permission_pending"):
        await compose_capabilities(*args, LateGate())
    await approve(store)
    gate = LateGate()
    gate.bind(Open())
    built = await compose_capabilities(*args, gate)
    scope = ExecutionScope(ArtifactRef("lab", "d"), Actor("sam"), "req-1", 10**9, "l")
    egress = built.capabilities.context(scope).egress()
    posted = await egress.connection("crm").request("POST", "/leads", json={"n": 1})
    fetched = await egress.connection("public-feed").request("GET", "/items")
    assert (posted.status, fetched.status) == (200, 200)
    token = OPERATOR["secrets"]["crm-api"]
    assert transport.headers[0]["Authorization"] == "Bearer " + token
    assert "Authorization" not in transport.headers[1]
    sent = [frame for frame in log.frames if frame[1].startswith("egress:")]
    assert [(f[1], f[2]) for f in sent] == [
        ("egress:crm", "POST started"),
        ("egress:crm", "POST 200"),
        ("egress:public-feed", "GET started"),
        ("egress:public-feed", "GET 200"),
    ]


class Unchecked(Transport):
    """A transport that reports no address policy."""

    address_policy = None


async def test_the_host_refuses_a_transport_without_the_public_address_policy(
    tmp_path: Path,
) -> None:
    host_deployment = deployment(tmp_path)
    store = DurableStore()
    check_bindings(host_deployment, bindings(store, Transport()))
    for transport in (Unchecked(), HttpsTransport(allow_private_hosts=True)):
        refused = DatabricksBindings(
            store, egress=replace(egress_binding(), transport=transport)
        )
        with pytest.raises(ValueError, match="public-address policy"):
            check_bindings(host_deployment, refused)
    assert PRIVATE_ALLOWED is not PUBLIC_ONLY
