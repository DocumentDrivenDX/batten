"""Identity in the capability lab: the lab hard-codes one person, so this builds the person,
the batch actor and the credentials the way a host does, and uses governed data through them.

Identity is not a `HostCapabilities` binding. A host supplies `HostServices.identity` and the
capabilities see only the resulting `ExecutionScope.principal`; the one thing a capability
receives from the provider is the person's credential, through `ForwardedCredentials`."""

from dataclasses import replace

import pytest
from batten.asgi import LocalIdentities
from batten.capabilities import GovernedBindingConfig, HostCapabilities
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import GovernedError, source
from batten.hosting.databricks.identity import ForwardedCredentials, TokenVault
from conftest import SETTINGS, Capture, Gate

SAM = Actor("user:sam@example.org", session="1@2")
TOKEN = "tok-sam"


def context_for(bindings, vault: TokenVault, actor: Actor):
    governed = GovernedBindingConfig(
        bindings["governed"].executor, ForwardedCredentials(vault)
    )
    capture = Capture()
    rest = {name: value for name, value in bindings.items() if name != "governed"}
    caps = HostCapabilities(Gate(), capture, SETTINGS, governed=governed, **rest)
    scope = ExecutionScope(ArtifactRef("lab", "d"), actor, "req-1", 10**9, "l")
    return caps.context(scope), capture


async def test_governed_reads_use_the_callers_vault_token_and_release_it(bindings):
    vault = TokenVault()
    context, capture = context_for(bindings, vault, SAM)
    table = source(context, "invoices")
    with vault.hold(SAM, TOKEN):
        await table.insert({"id": "inv-1", "status": "open", "total": 1.0})
        result = await table.query(["id"], where={"id": "inv-1"})
    assert result.rows == (("inv-1",),)
    with pytest.raises(GovernedError):
        await table.query(
            ["id"], where={"id": "inv-1"}
        )  # the hold ended with the request
    assert TOKEN not in repr(capture.frames) and TOKEN not in repr(result)


async def test_a_batch_actor_has_no_credential(bindings):
    vault = TokenVault()
    batch = replace(SAM, kind="batch")
    context, _ = context_for(bindings, vault, batch)
    with vault.hold(SAM, TOKEN), pytest.raises(GovernedError):
        await source(context, "invoices").query(["id"])


async def test_another_persons_token_is_not_lent(bindings):
    vault = TokenVault()
    other = Actor("user:kim@example.org", session="3@2")
    context, _ = context_for(bindings, vault, other)
    with vault.hold(SAM, TOKEN), pytest.raises(GovernedError):
        await source(context, "invoices").query(["id"])


async def test_identity_allows_only_granted_operations():
    people = {
        "sam": {"operations": ["read"], "profile": {}},
        "alex": {"operations": [], "profile": {}},
    }
    identities = LocalIdentities(people, max_sessions=4, ttl_seconds=60)
    sam = identities.resolve(identities.login("sam"))
    alex = identities.resolve(identities.login("alex"))
    assert sam is not None and alex is not None
    assert await identities.check(sam, "read")
    assert not await identities.check(sam, "write")
    assert not await identities.check(alex, "read")
    assert not await identities.check(replace(sam, session="forged"), "read")
    batch = identities.service("sam")
    assert batch is not None and batch.kind == "batch"
    assert await identities.check(batch, "read")
    identities.release(batch)
    assert not await identities.check(batch, "read")
