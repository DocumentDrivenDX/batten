"""The host asks before the provider sees a call, and records every refusal with its code."""

from __future__ import annotations

from dataclasses import replace

import pytest
from batten.contracts import (
    Actor,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    Resource,
)
from batten.entitlements import EntitlementRow
from batten.runtime import Host
from entitled import ADA, ARTIFACT, KEY, OPERATIONS, Application, change, row


@pytest.mark.parametrize(
    ("rows", "call", "status", "code"),
    [
        ([row("ada", "workspace", "A")], change(), "succeeded", None),
        ([row("ada", "workspace", "A")], change({"string": "one"}), "succeeded", None),
        ([], change(), "denied", "not_entitled"),
        ([row("ada", "item", "*")], change("none"), "denied", "not_entitled"),
        ([row("ada", "item", "one", "deny")], change(), "denied", "excluded"),
        ([row("ada", "item", "*")], change(None), "invalid", "resource_required"),
        ([row("ada", "item", "*")], change(""), "invalid", "resource_required"),
        ([row("ada", "item", "*")], change(["one"]), "invalid", "resource_required"),
        # What the caller says about the parent decides nothing.
        (
            [row("ada", "workspace", "A")],
            change("two", workspace="A"),
            "denied",
            "not_entitled",
        ),
    ],
)
async def test_each_answer(
    rows: list[EntitlementRow], call: OperationCall, status: str, code: str | None
) -> None:
    app = Application()
    app.rows = rows
    async with app.host() as host:
        found = await host.invoke(call)
    assert (found.status, found.code) == (status, code)
    assert len(app.ran) == (status == "succeeded")
    if code is not None:
        assert app.refusals() == [("change", status, code)]


async def test_a_failing_row_read_runs_nothing() -> None:
    """Conformance 4."""
    app = Application(row("ada", "item", "*"))
    app.rows_error = OSError("down")
    async with app.host() as host:
        found = await host.invoke(change())
    assert (found.status, found.code) == ("unavailable", "entitlement_unavailable")
    assert app.ran == []


async def test_the_record_names_the_resource_and_never_its_contents() -> None:
    app = Application()
    async with app.host() as host:
        await host.invoke(change("two", secret="not for the record"))
        await host.invoke(change(None))
    (_, _, refused), (_, _, missing) = (f for f in app.frames if f[0] == "change")
    assert dict(refused.attributes) == {
        "resource_kind": "item",
        "resource_action": "change",
        "resource_id": "two",
    }
    assert "resource_id" not in missing.attributes
    assert missing.omitted == ("resource_id",)


async def test_a_role_is_still_needed_and_is_asked_first() -> None:
    app = Application(row("ada", "item", "*"))
    app.denied.add("change")
    async with app.host() as host:
        assert (await host.invoke(change())).code == "denied"
        assert app.resolved == []
        app.denied = {"locate"}  # the caller may not read the record at all
        assert (await host.invoke(change())).code == "not_entitled"
    assert app.ran == []


async def test_a_row_takes_effect_at_the_next_call() -> None:
    app = Application(row("ada", "item", "*"))
    async with app.host() as host:
        assert (await host.invoke(change())).status == "succeeded"
        app.rows.append(row("ada", "item", "one", "deny"))
        assert (await host.invoke(change())).code == "excluded"
        app.rows.pop()
        assert (await host.invoke(change())).status == "succeeded"


async def test_the_check_reads_in_the_callers_own_scope() -> None:
    """One scope is all a full host has, and the call already holds it."""
    app = Application(row("ada", "item", "*"))
    async with app.host(max_concurrency=1) as host:
        assert (await host.invoke_scoped(change())).status == "succeeded"
        assert (await host.invoke(change())).status == "succeeded"
        assert host._scopes == {}


async def test_a_scope_that_is_not_live_is_named_as_the_reason() -> None:
    app = Application(row("ada", "item", "*"))
    async with app.host() as host:

        async def in_scope(*, ends_in_check: bool) -> str | None:
            scope = await host.open_scope(ADA, KEY)
            if not ends_in_check:
                await host.close_scope(scope)
            else:
                app.on_locate = lambda: host._draining_scopes.add(scope.lease_id)
            return (await host.invoke(replace(change(), scope=scope))).code

        assert await in_scope(ends_in_check=False) == "scope_invalid"
        assert app.resolved == []
        assert await in_scope(ends_in_check=True) == "scope_invalid"
        assert app.ran == []


async def test_a_job_is_decided_by_its_grants() -> None:
    app = Application()
    job = Actor("job", "session-9", "batch")
    async with app.host() as host:
        assert (await host.invoke(change(actor=job))).status == "succeeded"
        app.denied.add("change")
        assert (await host.invoke(change(actor=job))).status == "denied"
    assert app.resolved == []


async def test_an_operation_without_a_resource_is_not_checked() -> None:
    app = Application()
    app.rows_error = OSError("down")
    async with app.host() as host:
        found = await host.invoke(OperationCall("free", {}, ADA))
    assert found.status == "succeeded"


def test_a_host_without_the_check_refuses_the_declaration() -> None:
    app = Application()
    config, services = (
        HostConfig(ARTIFACT, OPERATIONS, 4, 5.0),
        HostServices(app, app, app),
    )
    with pytest.raises(ValueError, match="entitlements needed"):
        Host(config, services)
    plain = tuple(op for op in OPERATIONS if op.resource is None)
    assert Host(replace(config, operations=plain), services).entitlements is None


def test_an_operation_with_a_resource_takes_no_selection() -> None:
    """A selection names its records outside the inputs, where no check would see them."""
    resource = Resource("item", "item", "read")
    with pytest.raises(ValueError, match="takes no selection"):
        Operation("get", False, ("get_many",), resource=resource)
    with pytest.raises(ValueError, match="resource fact"):
        Operation("get", False, (), (("resource_id", "x"),), resource=resource)
    with pytest.raises(ValueError, match="names its kind"):
        Resource("item", "", "read")
