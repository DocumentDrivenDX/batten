from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

import pytest
from batten.asgi.approval import StaticRoles, approval_app
from batten.contracts import Actor
from batten.permissions import Draft, Ledger, MemoryStore, PermissionsError
from starlette.requests import Request
from starlette.testclient import TestClient

ORIGIN = "https://approvals.example.cloud.databricks.com"
SHA = "b" * 64
EXTERNAL = Draft(
    "egress/host/api.example.com", {"methods": ["GET", "POST"]}, True, "external"
)
CREDENTIAL = Draft(
    "secrets/use/crm-api", {}, True, "credential", "ignore <b>this</b>\x07"
)
DATA = Draft("governed/table/main.sales.invoices", {"access": "read"}, True, "data")
TABLE = {
    "user:ops@example.com": ["operator"],
    "user:ops2@example.com": ["operator"],
    "user:keeper@example.com": ["secret-owner"],
    "user:sales@example.com": ["owner:governed/table/main.sales."],
    "user:author@example.com": ["operator"],
}


class Audit:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str]] = []

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.frames.append((actor.subject, operation, status))


async def identify(request: Request) -> str | None:
    return request.headers.get("x-test-user")


@pytest.fixture
async def world() -> tuple[Ledger, Audit, Callable[[str | None], TestClient]]:
    ledger, audit = Ledger(MemoryStore()), Audit()
    await ledger.submit(
        "desk",
        "r1",
        SHA,
        [EXTERNAL, CREDENTIAL, DATA],
        requested_by="databricks-host",
        authors=("user:author@example.com",),
    )
    app = approval_app(ledger, identify, StaticRoles(TABLE), ORIGIN, audit)

    def client(user: str | None) -> TestClient:
        headers = {} if user is None else {"x-test-user": user}
        return TestClient(app, base_url=ORIGIN, headers=headers)

    return ledger, audit, client


def request_of(ledger_items: list[dict[str, object]], key: str) -> dict[str, object]:
    return next(i for i in ledger_items if i["key"] == key)


def pending(client: TestClient) -> list[dict[str, object]]:
    return client.get("/api/requests").json()["requests"]


def decide(
    client: TestClient,
    item: dict[str, object],
    outcome: str = "approve",
    *,
    extra: dict[str, object] | None = None,
):
    return client.post(
        f"/api/requests/{item['id']}/decide",
        json={"outcome": outcome, "expected_version": item["version"], **(extra or {})},
        headers={"origin": ORIGIN},
    )


async def test_an_unknown_person_gets_one_refusal_and_no_ledger_call(world) -> None:
    ledger, audit, client = world
    for user in (None, "user:stranger@example.com"):
        found = client(user).get("/api/requests")
        assert (found.status_code, found.json()) == (
            403,
            {"status": "refused", "code": "denied"},
        )
    assert {frame[1] for frame in audit.frames} == {"permissions:denied"}
    assert (await ledger.grants("desk", "r1")).unmet()


async def test_the_role_table_decides_what_each_person_sees(world) -> None:
    _, _, client = world
    assert {i["key"] for i in pending(client("user:ops@example.com"))} == {
        "egress/host/api.example.com",
        "secrets/use/crm-api",
        "governed/table/main.sales.invoices",
    }
    assert [i["key"] for i in pending(client("user:keeper@example.com"))] == [
        "secrets/use/crm-api"
    ]
    assert [i["key"] for i in pending(client("user:sales@example.com"))] == [
        "governed/table/main.sales.invoices"
    ]


async def test_a_role_that_does_not_cover_the_risk_class_cannot_decide(world) -> None:
    _, _, client = world
    seen = pending(client("user:ops@example.com"))
    external = request_of(seen, "egress/host/api.example.com")
    for user in ("user:keeper@example.com", "user:sales@example.com"):
        refused = decide(client(user), external)
        assert (refused.status_code, refused.json()["code"]) == (
            403,
            "approval_insufficient",
        )
    assert decide(client("user:ops@example.com"), external).json() == {
        "status": "approved"
    }


async def test_the_author_of_the_release_cannot_approve_it(world) -> None:
    _, _, client = world
    author = client("user:author@example.com")
    refused = decide(author, request_of(pending(author), "egress/host/api.example.com"))
    assert (refused.status_code, refused.json()["code"]) == (403, "approval_self")


async def test_a_credential_needs_two_different_approvers(world) -> None:
    ledger, _, client = world
    ops, keeper = client("user:ops@example.com"), client("user:keeper@example.com")
    first = decide(ops, request_of(pending(ops), "secrets/use/crm-api"))
    assert first.json() == {"status": "pending"}
    assert (await ledger.key_status("desk", "r1", "secrets/use/crm-api")) == "pending"
    again = decide(ops, request_of(pending(ops), "secrets/use/crm-api"))
    assert (again.status_code, again.json()["code"]) == (409, "approval_conflict")
    second = decide(keeper, request_of(pending(keeper), "secrets/use/crm-api"))
    assert second.json() == {"status": "approved"}


async def test_a_client_cannot_supply_who_or_what_role(world) -> None:
    _, _, client = world
    ops = client("user:keeper@example.com")
    item = request_of(
        pending(client("user:ops@example.com")), "egress/host/api.example.com"
    )
    extras: list[dict[str, object]] = [
        {"subject": "user:ops@example.com"},
        {"roles": ["operator"]},
        {"approver": "x"},
    ]
    for extra in extras:
        assert decide(ops, item, extra=extra).status_code == 400
    assert decide(ops, item).json()["code"] == "approval_insufficient"


async def test_a_mutation_needs_the_apps_own_origin_and_json(world) -> None:
    _, _, client = world
    ops = client("user:ops@example.com")
    item = request_of(pending(ops), "egress/host/api.example.com")
    path = f"/api/requests/{item['id']}/decide"
    body = {"outcome": "approve", "expected_version": item["version"]}
    assert ops.post(path, json=body).status_code == 403
    assert (
        ops.post(
            path, json=body, headers={"origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert (
        ops.post(
            path, content=b"outcome=approve", headers={"origin": ORIGIN}
        ).status_code
        == 400
    )
    nested = ops.post(
        path,
        content='{"outcome": ' + "[" * 1500 + "]" * 1500 + "}",
        headers={"origin": ORIGIN, "content-type": "application/json"},
    )
    assert (nested.status_code, nested.json()["code"]) == (400, "invalid_request")


async def test_a_double_submit_is_one_decision(world) -> None:
    ledger, _, client = world
    ops = client("user:ops@example.com")
    item = request_of(pending(ops), "egress/host/api.example.com")
    assert decide(ops, item).json() == {"status": "approved"}
    assert decide(ops, item).json() == {"status": "approved"}
    decided = [e for e in await ledger.events() if e.kind == "decided"]
    assert len(decided) == 1


async def test_conditions_may_narrow_and_never_widen(world) -> None:
    ledger, _, client = world
    ops = client("user:ops@example.com")
    item = request_of(pending(ops), "egress/host/api.example.com")
    widened = decide(ops, item, extra={"conditions": {"methods": ["GET", "DELETE"]}})
    assert (widened.status_code, widened.json()["code"]) == (400, "invalid_request")
    assert decide(ops, item, extra={"conditions": {"methods": ["GET"]}}).json() == {
        "status": "approved"
    }
    items = (await ledger.grants("desk", "r1")).items
    assert next(i for i in items if i.key == item["key"]).params == {"methods": ["GET"]}


async def test_author_text_is_returned_inert(world) -> None:
    _, _, client = world
    item = request_of(pending(client("user:keeper@example.com")), "secrets/use/crm-api")
    assert "\x07" not in str(item["rationale"])
    page = client(None).get("/")
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert "textContent" in client(None).get("/assets/approval.js").text


async def test_revoke_ends_a_grant_and_a_stale_version_conflicts(world) -> None:
    ledger, audit, client = world
    ops = client("user:ops@example.com")
    item = request_of(pending(ops), "egress/host/api.example.com")
    assert decide(ops, item).json() == {"status": "approved"}
    stale = decide(ops, item, "deny")
    assert stale.json()["code"] == "approval_conflict"
    grants = ops.get("/api/grants").json()["grants"]
    assert [(g["key"], g["unenforced"]) for g in grants] == [(item["key"], [])]
    gone = ops.post(
        f"/api/grants/{grants[0]['grant']}/revoke",
        json={"reason": "no longer needed"},
        headers={"origin": ORIGIN},
    )
    assert gone.json() == {"status": "revoked"}
    assert (
        await ledger.key_status("desk", "r1", "egress/host/api.example.com")
        == "revoked"
    )
    missing = ops.post("/api/grants/nope/revoke", json={}, headers={"origin": ORIGIN})
    assert missing.status_code == 404
    assert ("user:ops@example.com", "permissions:revoke", "ok") in audit.frames
    assert ops.get("/api/verify").json() == {"verified": True}


class Broken(MemoryStore):
    async def read(self, after: int, limit: int):
        raise PermissionsError("ledger_unavailable")


async def test_an_unreadable_ledger_is_a_503_that_names_no_database() -> None:
    app = approval_app(Ledger(Broken()), identify, StaticRoles(TABLE), ORIGIN)
    found = TestClient(
        app, base_url=ORIGIN, headers={"x-test-user": "user:ops@example.com"}
    )
    refused = found.get("/api/requests")
    assert (refused.status_code, refused.json()) == (
        503,
        {"status": "refused", "code": "ledger_unavailable"},
    )
