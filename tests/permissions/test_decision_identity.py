import dataclasses
from collections.abc import Mapping
from typing import cast

import pytest
from batten.asgi.approval import StaticRoles, approval_app
from batten.permissions import (
    IDENTITIES,
    LOCAL_APPROVER,
    LOCAL_POLICY,
    Approver,
    Draft,
    Ledger,
    MemoryStore,
    PermissionsError,
    default_allow,
)
from batten.permissions._emit import Emitter
from starlette.requests import Request
from starlette.testclient import TestClient

ORIGIN = "https://approvals.example.cloud.databricks.com"
SHA = "c" * 64
HOST = Draft("egress/host/api.example.com", {"methods": ["GET"]}, True, "external")
OPS = frozenset({"operator"})


def person(identity: str, subject: str = "ops") -> Approver:
    return Approver(subject, OPS, identity)


async def submitted(ledger: Ledger | None = None):
    ledger = ledger or Ledger(MemoryStore())
    (request,) = await ledger.submit("desk", "r1", SHA, [HOST], requested_by="author")
    return ledger, request


async def test_every_identity_is_recorded_on_the_decision() -> None:
    assert IDENTITIES == ("workspace", "headers", "policy")
    for identity in IDENTITIES:
        ledger, request = await submitted()
        await ledger.decide(
            request.id,
            "approve",
            person(identity),
            decision_id="d1",
            expected_version=1,
        )
        (listed,) = await ledger.listing()
        assert [d.identity for d in listed.decisions] == [identity]


async def test_an_unknown_identity_is_refused_before_anything_is_appended() -> None:
    store = MemoryStore()
    ledger, request = await submitted(Ledger(store))
    before = len(await store.read(0, 100))
    for bad in ("", "typed", "Workspace"):
        with pytest.raises(PermissionsError) as refused:
            await ledger.decide(
                request.id,
                "approve",
                person(bad),
                decision_id="d1",
                expected_version=1,
            )
        assert (refused.value.code, refused.value.detail) == (
            "invalid_request",
            "identity",
        )
    with pytest.raises(PermissionsError) as withdrawn:
        await ledger.withdraw(request.id, "ops", "typed")
    assert withdrawn.value.code == "invalid_request"
    assert len(await store.read(0, 100)) == before


async def test_revocation_and_withdrawal_record_their_identity() -> None:
    ledger, request = await submitted()
    await ledger.decide(
        request.id, "approve", person("workspace"), decision_id="d1", expected_version=1
    )
    (listed,) = await ledger.listing()
    await ledger.revoke(listed.grant or "", "done", person("headers"))
    ledger2, second = await submitted()
    await ledger2.withdraw(second.id, "operator:ops", "workspace")
    revoked = [e for e in await ledger.events() if e.kind == "revoked"]
    withdrawn = [e for e in await ledger2.events() if e.kind == "withdrawn"]
    assert [e.body["identity"] for e in revoked] == ["headers"]
    assert [e.body["identity"] for e in withdrawn] == ["workspace"]
    with pytest.raises(PermissionsError):
        await ledger.revoke(listed.grant or "", "again", person("typed"))


async def test_envelopes_and_default_allow_record_policy(tmp_path) -> None:
    ledger = Ledger(MemoryStore())
    await ledger.add_envelope("ok", "egress/host/*", "approve", person("workspace"))
    await submitted(ledger)
    decided = [e for e in await ledger.events() if e.kind == "decided"]
    assert [
        cast(Mapping[str, object], e.body["decision"])["identity"] for e in decided
    ] == ["policy"]
    local = Ledger(MemoryStore(), LOCAL_POLICY)
    await default_allow(local, "desk", "r1", SHA, [HOST])
    (listed,) = await local.listing()
    assert LOCAL_APPROVER.identity == "policy"
    assert [d.identity for d in listed.decisions] == ["policy"]


async def test_a_superseded_request_is_withdrawn_as_policy() -> None:
    ledger, _ = await submitted()
    other = dataclasses.replace(HOST, params={"methods": ["POST"]})
    await ledger.submit("desk", "r1", SHA, [other], requested_by="author")
    withdrawn = [e for e in await ledger.events() if e.kind == "withdrawn"]
    assert [e.body["identity"] for e in withdrawn] == ["policy"]


async def forged(kind: str, value: object = None) -> Ledger:
    ledger, request = await submitted()
    await ledger.decide(
        request.id, "approve", person("headers"), decision_id="d1", expected_version=1
    )
    (listed,) = await ledger.listing()
    store = MemoryStore()
    state = ledger._state
    emit = Emitter(type(state)(), "2026-01-01T00:00:00+00:00")
    for event in await ledger.events():
        body = dict(event.body)
        if event.kind == "decided":
            inner = dict(body["decision"])
            inner.pop("identity")
            if kind == "decided":
                if value is not None:
                    inner["identity"] = value
            else:
                inner["identity"] = "headers"
            body["decision"] = inner
        emit.add(event.kind, event.subject, event.actor, body)
    if kind == "revoked":
        emit.add(
            "revoked",
            request.id,
            "ops",
            {"grant": listed.grant, "reason": "x"},
        )
    await store.append(0, emit.events)
    return Ledger(store)


async def test_an_event_without_the_field_makes_the_ledger_unavailable() -> None:
    for kind in ("decided", "revoked"):
        ledger = await forged(kind)
        with pytest.raises(PermissionsError) as refused:
            await ledger.listing()
        assert (refused.value.code, refused.value.detail) == (
            "ledger_unavailable",
            "format",
        )
    with pytest.raises(PermissionsError) as unknown:
        await (await forged("decided", "typed")).listing()
    assert unknown.value.detail == "format"


async def test_a_withdrawal_without_the_field_makes_the_ledger_unavailable() -> None:
    ledger, request = await submitted()
    store = MemoryStore()
    emit = Emitter(type(ledger._state)(), "2026-01-01T00:00:00+00:00")
    for event in await ledger.events():
        emit.add(event.kind, event.subject, event.actor, event.body)
    emit.add("withdrawn", request.id, "ops", {})
    await store.append(0, emit.events)
    with pytest.raises(PermissionsError) as refused:
        await Ledger(store).listing()
    assert (refused.value.code, refused.value.detail) == (
        "ledger_unavailable",
        "format",
    )


TABLE = {"user:ops@example.com": ["operator"]}


async def identified(request: Request) -> str | None:
    return request.headers.get("x-test-user")


async def app_decision(mode: str) -> tuple[Ledger, dict[str, object]]:
    ledger, _ = await submitted()
    app = approval_app(ledger, identified, StaticRoles(TABLE), ORIGIN, identity=mode)
    client = TestClient(
        app, base_url=ORIGIN, headers={"x-test-user": "user:ops@example.com"}
    )
    item = client.get("/api/requests").json()["requests"][0]
    reply = client.post(
        f"/api/requests/{item['id']}/decide",
        json={"outcome": "approve", "expected_version": item["version"]},
        headers={"origin": ORIGIN},
    )
    assert reply.json() == {"status": "approved"}
    shown = client.get("/api/grants").json()["grants"][0]["approvals"]
    return ledger, {"shown": shown}


async def test_the_approval_app_records_and_shows_its_mode() -> None:
    for mode in ("workspace", "headers"):
        ledger, seen = await app_decision(mode)
        (listed,) = await ledger.listing()
        assert [(d.approver, d.identity) for d in listed.decisions] == [
            ("user:ops@example.com", mode)
        ]
        assert seen["shown"] == [{"approver": "user:ops@example.com", "identity": mode}]


async def test_the_app_defaults_to_the_weaker_claim() -> None:
    ledger, _ = await submitted()
    app = approval_app(ledger, identified, StaticRoles(TABLE), ORIGIN)
    client = TestClient(
        app, base_url=ORIGIN, headers={"x-test-user": "user:ops@example.com"}
    )
    item = client.get("/api/requests").json()["requests"][0]
    client.post(
        f"/api/requests/{item['id']}/decide",
        json={"outcome": "approve", "expected_version": item["version"]},
        headers={"origin": ORIGIN},
    )
    (listed,) = await ledger.listing()
    assert [d.identity for d in listed.decisions] == ["headers"]


async def test_permissions_list_shows_how_each_approver_was_identified() -> None:
    from batten.hosting.databricks._permissions_cli import row

    ledger, request = await submitted()
    await ledger.decide(
        request.id, "approve", person("workspace"), decision_id="d1", expected_version=1
    )
    (listed,) = await ledger.listing()
    assert row(listed)["decisions"] == [
        {"approver": "ops", "role": "operator", "identity": "workspace"}
    ]
