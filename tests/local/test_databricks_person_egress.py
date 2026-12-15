"""A declared connection acting as the signed-in person on the Databricks host, with fakes."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest
from batten.capabilities import InvocationContext
from batten.capabilities.compose import LateGate
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    compose_capabilities,
)
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._egress import (
    WORKSPACE,
    ForwardedPersonTokens,
    PersonExchange,
    egress_binding,
)
from batten.hosting.databricks.identity import ForwardedCredentials, TokenVault
from batten.network.egress import EgressError
from batten.permissions import Ledger, PermissionsError, Policy
from test_databricks_capabilities import OPS, DurableStore, Provider
from test_databricks_egress import Open, Transport, approve
from test_databricks_jobs_deployment import Log, build, identities

ANA, BEN = Actor("user:ana@example.org", "1@2"), Actor("user:ben@example.org", "3@4")
CRM, SPACE = "crm.example.com", "workspace.example.com"
CAPABILITIES = {
    "connections": [
        {
            "id": name,
            "host": host,
            "methods": ["GET"],
            "auth": {"person": {"audience": audience}},
        }
        for name, host, audience in (
            ("crm", CRM, "crm"),
            ("workspace", SPACE, WORKSPACE),
            ("unknown", CRM, "unknown"),
        )
    ]
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


async def exchanged(token: str) -> str | None:
    """The token server: ana has an account with the other service, ben does not."""
    return "crm-ana" if token == "tok-ana" else None


class Lab:
    def __init__(self, tmp_path: Path) -> None:
        archive, directory, approval = build(
            tmp_path, None, identities(service=False), CAPABILITIES
        )
        self.deployment = load(directory, archive, approval)
        self.store, self.transport, self.log = DurableStore(), Transport(), Log()
        self.bindings = DatabricksBindings(
            self.store,
            egress=replace(egress_binding(), transport=self.transport),
            person_exchange=PersonExchange({"crm": exchanged}, SPACE),
        )

    async def compose(self, bindings: DatabricksBindings | None = None):
        gate = LateGate()
        gate.bind(Open())
        return await compose_capabilities(
            self.deployment,
            bindings or self.bindings,
            ForwardedCredentials(),
            self.log,
            Provider(),
            gate,
        )

    async def approved(self):
        with pytest.raises(PermissionsError, match="permission_pending"):
            await self.compose()
        await approve(self.store)
        return (await self.compose()).capabilities


def context(capabilities, actor: Actor) -> InvocationContext:
    scope = ExecutionScope(ArtifactRef("lab", "d"), actor, "req-1", 10**9, "l")
    return capabilities.context(scope)


def authorizations(transport: Transport) -> list[str]:
    return [headers["Authorization"] for headers in transport.headers]


async def test_each_service_gets_the_persons_token_made_for_it(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    capabilities = await lab.approved()
    with TokenVault().hold(ANA, "tok-ana"):
        egress = context(capabilities, ANA).egress()
        assert (await egress.connection("crm").request("GET", "/")).status == 200
        assert (await egress.connection("workspace").request("GET", "/")).status == 200
        with pytest.raises(EgressError, match="permission_denied"):
            await egress.connection("unknown").request("GET", "/")
    assert authorizations(lab.transport) == ["Bearer crm-ana", "Bearer tok-ana"]
    assert "ana" not in repr([frame[1:] for frame in lab.log.frames])


async def test_nobody_else_gets_a_token_and_nothing_falls_back(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    capabilities = await lab.approved()

    async def refused(actor: Actor) -> None:
        for name in ("crm", "workspace"):
            with pytest.raises(EgressError, match="permission_denied"):
                await (
                    context(capabilities, actor)
                    .egress()
                    .connection(name)
                    .request("GET", "/")
                )

    await refused(ANA)  # no request is in flight
    with TokenVault().hold(ANA, "tok-ana"):
        await refused(BEN)
        await refused(replace(ANA, kind="batch"))
    with TokenVault().hold(BEN, "tok-ben"), pytest.raises(EgressError):
        await context(capabilities, BEN).egress().connection("crm").request("GET", "/")
    assert lab.transport.headers == []


async def test_two_people_at_once_keep_their_own_tokens(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    capabilities = await lab.approved()

    async def ask(actor: Actor, token: str) -> None:
        with TokenVault().hold(actor, token):
            await asyncio.sleep(0)
            egress = context(capabilities, actor).egress()
            await egress.connection("workspace").request("GET", "/")

    await asyncio.gather(ask(ANA, "tok-ana"), ask(BEN, "tok-ben"))
    assert sorted(authorizations(lab.transport)) == ["Bearer tok-ana", "Bearer tok-ben"]


async def test_revoking_the_pair_stops_the_next_request(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    capabilities = await lab.approved()
    ledger = Ledger(lab.store, Policy())
    artifact = lab.deployment.artifact
    grants = await ledger.grants(artifact.id, artifact.digest)
    assert {item.key for item in grants.items} >= {
        f"egress/person/crm@{CRM}",
        f"egress/person/{WORKSPACE}@{SPACE}",
        f"egress/host/{CRM}",
    }
    with TokenVault().hold(ANA, "tok-ana"):
        crm = context(capabilities, ANA).egress().connection("crm")
        await crm.request("GET", "/")
        pair = next(i for i in grants.items if i.key == f"egress/person/crm@{CRM}")
        await ledger.revoke(ledger._state.granted[pair.request], "account closed", OPS)
        with pytest.raises(EgressError, match="permission_denied"):
            await crm.request("GET", "/")
        space = context(capabilities, ANA).egress().connection("workspace")
        assert (await space.request("GET", "/")).status == 200
    assert len(lab.transport.headers) == 2


async def test_a_host_without_an_exchange_refuses_the_release(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    await lab.approved()
    with pytest.raises(EgressError, match="capability_unavailable"):
        await lab.compose(replace(lab.bindings, person_exchange=None))


async def test_the_forwarded_token_goes_only_to_its_own_workspace() -> None:
    tokens = ForwardedPersonTokens(PersonExchange({}, SPACE), ForwardedCredentials())
    nowhere = ForwardedPersonTokens(PersonExchange(), ForwardedCredentials())
    with TokenVault().hold(ANA, "tok-ana"):
        assert await tokens.token(ANA, WORKSPACE, SPACE) == "tok-ana"
        assert await tokens.token(ANA, WORKSPACE, CRM) is None
        assert await nowhere.token(ANA, WORKSPACE, SPACE) is None
    for bad in (
        lambda: PersonExchange({WORKSPACE: exchanged}),
        lambda: PersonExchange({}, f"https://{SPACE}"),
    ):
        with pytest.raises(ValueError):
            bad()


async def test_a_token_that_arrives_after_the_request_is_dropped() -> None:
    waiting, go = asyncio.Event(), asyncio.Event()

    async def slow(token: str) -> str | None:
        waiting.set()
        await go.wait()
        return "crm-ana"

    tokens = ForwardedPersonTokens(
        PersonExchange({"crm": slow}), ForwardedCredentials()
    )
    with TokenVault().hold(ANA, "tok-ana"):
        late = asyncio.create_task(tokens.token(ANA, "crm", CRM))
        await waiting.wait()
    go.set()
    assert await late is None
