"""The capability lab declares every capability setting and asks for every kind of
permission. It is pure declaration: no application code, hooks or credentials."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.capabilities import (
    SETTINGS_KEYS,
    HostCapabilities,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.capabilities._declared import parse_declared
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.permissions import (
    LOCAL_POLICY,
    RISKS,
    Ledger,
    PermissionsError,
    default_allow,
)
from batten.permissions.sqlite import SqliteEventStore

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "examples/capability-lab/capability-lab.settings.json"
SETTINGS = json.loads(LAB.read_text())["settings"]
SHA = "a" * 64
# Declarations that name another declaration need it present to parse.
NEEDS = {"connections": ["secrets"], "agents": ["model"]}
FAMILIES = {
    "egress/host",
    "secrets/send",
    "secrets/use",
    "jobs/run-as",
    "model/alias",
    "notify/channel",
    "realtime/channel",
    "governed/table",
    "messaging/resource",
    "storage/resource",
    "vector/resource",
    "graph/resource",
    "graph/write",
    "ontology/read",
    "ontology/invoke",
    "services/consumer",
    "people/read",
    "browser/source",
    "executables/tool",
    "platform/requirement",
    "tables/batch",
    "directory/read",
    "invitations/admit",
    "agent/session",
    "agent/tool/lab-assistant",
}


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    async def capture(self, actor, operation, invocation, status, mutation):
        pass


def test_the_lab_declares_every_capability_setting():
    assert set(SETTINGS) == SETTINGS_KEYS


def test_every_declaration_parses_into_something():
    declared = parse_declared(SETTINGS)
    assert declared.connections and declared.secrets and declared.aliases
    assert declared.channels and declared.realtime and declared.sources
    assert declared.jobs and declared.schedules and declared.messages
    assert declared.collections and declared.consumer
    assert declared.graph and declared.platform and declared.browser
    assert declared.ontology and declared.storage and declared.agents
    assert declared.people
    assert declared.batch and declared.directory and declared.invitations
    assert declared.executables


def test_it_asks_for_every_kind_of_permission_and_every_risk_class():
    drafts = permission_drafts(SETTINGS)
    assert {d.key.rsplit("/", 1)[0] for d in drafts} == FAMILIES
    assert {d.risk for d in drafts} == set(RISKS)
    assert any(not d.required for d in drafts)


@pytest.mark.parametrize("key", sorted(SETTINGS))
def test_each_capability_refuses_to_start_until_the_operator_binds_it(key):
    subset = {name: SETTINGS[name] for name in [key, *NEEDS.get(key, [])]}
    with pytest.raises(Exception) as refused:
        HostCapabilities(Gate(), Capture(), subset)
    assert "unknown capability setting" not in str(refused.value)
    assert getattr(refused.value, "code", "") != ""


async def test_local_default_allow_approves_the_whole_lab(tmp_path: Path):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), LOCAL_POLICY, lambda: datetime.now(UTC)
    )
    drafts = permission_drafts(SETTINGS)
    grants = await default_allow(ledger, "capability-lab", "r1", SHA, drafts)
    assert {i.key for i in grants.items} == {d.key for d in drafts}
    assert all(i.status == "approved" for i in grants.items)
    assert PermissionBindingConfig(ledger, "capability-lab", "r1", grants)
    assert await ledger.verify()


def scope() -> ExecutionScope:
    return ExecutionScope(ArtifactRef("lab", "d"), Actor("sam"), "req-1", 10**9, "l")


async def test_the_whole_lab_is_admitted_with_local_providers(bindings):
    caps = HostCapabilities(Gate(), Capture(), SETTINGS, **bindings)
    ctx = caps.context(scope())
    clients = [
        ctx.secrets(),
        ctx.egress(),
        ctx.ontology(),
        ctx.jobs(),
        ctx.notify(),
        ctx.graph(),
        ctx.realtime(),
        ctx.catalog(),
        ctx.models(),
        ctx.vectors(),
        ctx.messaging(),
        ctx.assets(),
        ctx.services(),
        ctx.browser(),
        ctx.storage("attachments"),
        ctx.batch_tables(),
        ctx.directory(),
        ctx.invitations(),
        ctx.executables(),
    ]
    assert all(client is not None for client in clients)


async def test_admission_waits_for_approval_and_default_allow_grants_it(
    bindings, tmp_path: Path
):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), LOCAL_POLICY, lambda: datetime.now(UTC)
    )
    drafts = permission_drafts(SETTINGS)
    await ledger.submit("capability-lab", "r1", SHA, drafts, requested_by="author")
    pending = await ledger.grants("capability-lab", "r1")
    with pytest.raises(PermissionsError) as waiting:
        HostCapabilities(
            Gate(),
            Capture(),
            SETTINGS,
            **bindings,
            permissions=PermissionBindingConfig(
                ledger, "capability-lab", "r1", pending
            ),
        )
    assert waiting.value.code == "permission_pending"
    grants = await default_allow(ledger, "capability-lab", "r1", SHA, drafts)
    caps = HostCapabilities(
        Gate(),
        Capture(),
        SETTINGS,
        **bindings,
        permissions=PermissionBindingConfig(ledger, "capability-lab", "r1", grants),
    )
    assert caps.context(scope()).egress() is not None
