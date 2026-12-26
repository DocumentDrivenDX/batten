from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.asgi.approval import StaticRoles, approval_app
from batten.hosting.databricks import _permissions_cli as cli
from batten.permissions import (
    DEFAULT_RULES,
    Approver,
    Draft,
    Ledger,
    MemoryStore,
    PermissionsError,
    Policy,
    Rule,
    principal_problem,
)
from batten.permissions.sqlite import SqliteEventStore
from starlette.requests import Request
from starlette.testclient import TestClient

SHA = "d" * 64
AT = datetime(2026, 12, 1, tzinfo=UTC)
ORIGIN = "https://approvals.example.cloud.databricks.com"
HOST = Draft("egress/host/api.example.com", {"methods": ["GET"]}, True, "external")
SECRET = Draft("secrets/use/crm-api", {}, True, "credential")
AUTHOR = "user:author@example.com"


def operator(subject: str, *roles: str) -> Approver:
    return Approver(subject, frozenset(roles or {"operator"}))


async def ledger_with(*drafts: Draft, authors: tuple[str, ...] = (AUTHOR,)) -> Ledger:
    found = Ledger(MemoryStore(), clock=lambda: AT)
    await found.submit(
        "desk", "r1", SHA, drafts, requested_by="databricks-host", authors=authors
    )
    return found


async def decide(found: Ledger, who: Approver, key: str) -> str:
    (item,) = [i for i in await found.listing() if i.request.key == key]
    return await found.decide(
        item.request.id,
        "approve",
        who,
        decision_id=f"d-{who.subject}",
        expected_version=item.version,
    )


async def test_an_author_in_other_capitals_cannot_approve() -> None:
    found = await ledger_with(HOST)
    with pytest.raises(PermissionsError, match="approval_self"):
        await decide(found, operator("user:Author@Example.COM"), HOST.key)


async def test_the_requester_in_other_capitals_cannot_approve() -> None:
    found = await ledger_with(HOST)
    with pytest.raises(PermissionsError, match="approval_self"):
        await decide(found, operator("DATABRICKS-HOST"), HOST.key)


async def test_two_spellings_of_one_approver_are_one_approver() -> None:
    found = await ledger_with(SECRET)
    first = operator("user:Ops@example.com", "operator")
    assert await decide(found, first, SECRET.key) == "pending"
    with pytest.raises(PermissionsError, match="approval_conflict"):
        await decide(found, operator("user:ops@EXAMPLE.com"), SECRET.key)
    other = operator("user:keeper@example.com", "secret-owner")
    assert await decide(found, other, SECRET.key) == "approved"


async def test_events_recorded_in_mixed_case_still_compare_as_one_person(
    tmp_path: Path,
) -> None:
    path = tmp_path / "p.db"
    first = Ledger(SqliteEventStore(path), clock=lambda: AT)
    await first.submit(
        "desk", "r1", SHA, [SECRET], requested_by="databricks-host", authors=(AUTHOR,)
    )
    await decide(first, operator("user:Ops@Example.com"), SECRET.key)
    again = Ledger(SqliteEventStore(path), clock=lambda: AT)
    with pytest.raises(PermissionsError, match="approval_conflict"):
        await decide(again, operator("user:OPS@example.com"), SECRET.key)
    recorded = [e.actor for e in await again.events() if e.kind == "decided"]
    assert recorded == ["user:Ops@Example.com"]
    (listed,) = await again.listing()
    assert listed.request.authors == ("databricks-host", AUTHOR)


async def test_the_command_refuses_an_author_in_other_capitals(
    tmp_path: Path,
) -> None:
    found = await ledger_with(HOST)
    (item,) = await found.listing()
    approve = cli.parser().parse_args([
        "approve",
        "app.bab",
        "deployment",
        item.request.id,
        "--as",
        "user:AUTHOR@example.com",
    ])
    with pytest.raises(PermissionsError, match="approval_self"):
        await cli.operate(found, approve)


async def test_the_dry_run_sees_the_same_person_in_other_capitals() -> None:
    found = await ledger_with(HOST)
    (item,) = await found.listing()
    who = cli.operator("user:Author@example.com")
    assert cli.forecast(found, item, who, set()) == ("failed", "approval_self")


async def test_the_dry_run_counts_two_spellings_as_one_approver() -> None:
    found = await ledger_with(SECRET)
    (item,) = await found.listing()
    who = cli.operator("user:ops@example.com")
    assert cli.forecast(found, item, who, {"user:OPS@example.com"}) == (
        "left",
        "needs_second_approver",
    )


TABLE = {"user:ops@example.com": ["operator"], "user:author@example.com": ["operator"]}


async def identify(request: Request) -> str | None:
    return request.headers.get("x-test-user")


async def test_the_approval_app_refuses_an_author_in_other_capitals() -> None:
    found = await ledger_with(HOST)
    app = approval_app(found, identify, StaticRoles(TABLE), ORIGIN)
    client = TestClient(
        app, base_url=ORIGIN, headers={"x-test-user": "user:Author@Example.com"}
    )
    listed = client.get("/api/requests")
    assert listed.status_code == 200
    (item,) = await found.listing()
    sent = client.post(
        f"/api/requests/{item.request.id}/decide",
        json={"outcome": "approve", "expected_version": item.version},
        headers={"origin": ORIGIN},
    )
    assert sent.status_code == 403
    assert sent.json()["code"] == "approval_self"


async def test_the_roles_table_is_matched_without_letter_case() -> None:
    roles = StaticRoles({"user:Ops@Example.com": ["operator"]})
    assert await roles.roles("user:ops@example.com") == frozenset({"operator"})
    assert await roles.roles("user:other@example.com") is None


@pytest.mark.parametrize(
    "text",
    [
        "user:ana@example.com",
        "user:Ana.Smith+tag@Example.COM",
        "user:ops",
    ],
)
def test_a_user_principal_is_well_formed(text: str) -> None:
    assert principal_problem(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "ana@example.com",
        "User:ana@example.com",
        "user:ana @example.com",
        "user:ana\t@example.com",
        "user:",
        "",
        "service-principal:abcdef12",
        "user:" + "a" * 130,
    ],
)
def test_anything_else_is_not(text: str) -> None:
    assert principal_problem(text) is not None


async def test_a_pending_request_holding_two_spellings_counts_them_as_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    three = Policy({
        **DEFAULT_RULES,
        "credential": Rule(frozenset({"operator", "secret-owner"}), 3, 90),
    })
    found = Ledger(MemoryStore(), three, clock=lambda: AT)
    await found.submit(
        "desk", "r1", SHA, [SECRET], requested_by="databricks-host", authors=(AUTHOR,)
    )
    with monkeypatch.context() as before:
        before.setattr("batten.permissions._ledger.fold_principal", lambda text: text)
        assert await decide(found, operator("user:ops@example.com"), SECRET.key) == (
            "pending"
        )
        assert await decide(found, operator("user:OPS@example.com"), SECRET.key) == (
            "pending"
        )
    third = operator("user:keeper@example.com", "secret-owner")
    assert await decide(found, third, SECRET.key) == "pending"
    fourth = operator("user:more@example.com")
    assert await decide(found, fourth, SECRET.key) == "approved"


async def test_a_grant_already_made_from_two_spellings_stays_approved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = await ledger_with(SECRET)
    with monkeypatch.context() as before:
        before.setattr("batten.permissions._ledger.fold_principal", lambda text: text)
        await decide(found, operator("user:ops@example.com"), SECRET.key)
        assert await decide(found, operator("user:OPS@example.com"), SECRET.key) == (
            "approved"
        )
    assert (await found.listing())[0].status == "approved"
