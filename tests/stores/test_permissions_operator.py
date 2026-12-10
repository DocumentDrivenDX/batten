"""The operator CLI and the approval app on real PostgreSQL (Unix socket, never TCP 5432)."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from batten.asgi.approval import StaticRoles, approval_app
from batten.hosting.databricks._permissions_cli import parser, run
from batten.permissions import Draft, Ledger, PermissionsError, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from pgsupport import SCHEMA
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.testclient import TestClient

pytestmark = pytest.mark.integration
SHA = "c" * 64
ORIGIN = "https://approvals.example.cloud.databricks.com"
EXTERNAL = Draft("egress/host/api.example.com", {"methods": ["GET"]}, True, "external")
CREDENTIAL = Draft("secrets/use/crm-api", {}, True, "credential")


@pytest.fixture
async def host(store_database: str, ledger_keys: LedgerKeys) -> AsyncIterator[Ledger]:
    """What a starting host does: submit its manifest's requests as the host, with authors."""
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=2))
    ledger = Ledger(PostgresEventStore(source, keys=ledger_keys), Policy())
    for application in ("desk", "gone"):
        await ledger.submit(
            application,
            "r1",
            SHA,
            [EXTERNAL, CREDENTIAL],
            requested_by="databricks-host",
            authors=("user:author@example.com",),
        )
    yield ledger
    await source.aclose()


async def cli(
    store_database: str,
    keys: LedgerKeys,
    capsys: pytest.CaptureFixture[str],
    *argv: str,
):
    code = await run(parser().parse_args(list(argv)), store_database, keys)
    assert code == 0
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


async def test_list_approve_reject_and_revoke_through_the_cli(
    host: Ledger,
    store_database: str,
    ledger_keys: LedgerKeys,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def go(*argv: str):
        return await cli(store_database, ledger_keys, capsys, *argv)

    listed = await go("list", "--application", "desk", "--status", "pending")
    assert {r["key"] for r in listed} == {
        "egress/host/api.example.com",
        "secrets/use/crm-api",
    }
    external = next(r for r in listed if r["risk"] == "external")["request"]
    credential = next(r for r in listed if r["risk"] == "credential")["request"]

    done = await go("approve", external[:12], "--as", "user:ops@example.com")
    assert done == [{"request": external, "status": "approved"}]
    first = await go("approve", credential, "--as", "user:ops@example.com")
    assert (
        first[0]["status"] == "pending"
    )  # a credential needs a second, different person
    second = await go("approve", credential, "--as", "user:ops2@example.com")
    assert second[0]["status"] == "approved"
    assert await host.key_status("desk", "r1", "secrets/use/crm-api") == "approved"

    approved = await go("list", "--application", "desk", "--status", "approved")
    grant = next(r for r in approved if r["request"] == external)["grant"]
    revoked = await go(
        "revoke", grant, "--as", "user:ops@example.com", "--reason", "stop"
    )
    assert revoked == [{"request": external, "grant": grant, "status": "revoked"}]
    assert (
        await host.key_status("desk", "r1", "egress/host/api.example.com") == "revoked"
    )
    assert await host.verify()


async def test_the_cli_enforces_the_ledgers_rules(
    host: Ledger,
    store_database: str,
    ledger_keys: LedgerKeys,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listed = await cli(
        store_database, ledger_keys, capsys, "list", "--application", "desk"
    )
    external = next(r for r in listed if r["risk"] == "external")["request"]
    with pytest.raises(PermissionsError, match="approval_self"):
        await run(
            parser().parse_args([
                "approve",
                external,
                "--as",
                "user:author@example.com",
            ]),
            store_database,
            ledger_keys,
        )
    with pytest.raises(ValueError, match="--as must name a person"):
        await run(
            parser().parse_args(["approve", external, "--as", "ops"]),
            store_database,
            ledger_keys,
        )
    with pytest.raises(PermissionsError, match="unknown_request"):
        await run(
            parser().parse_args(["approve", "zz", "--as", "user:o@example.com"]),
            store_database,
            ledger_keys,
        )


async def test_orphans_are_listed_and_prune_ends_what_they_hold(
    host: Ledger,
    store_database: str,
    ledger_keys: LedgerKeys,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    listed = await cli(
        store_database, ledger_keys, capsys, "list", "--application", "gone"
    )
    external = next(r for r in listed if r["risk"] == "external")["request"]
    await cli(
        store_database,
        ledger_keys,
        capsys,
        "approve",
        external,
        "--as",
        "user:ops@example.com",
    )
    live = tmp_path / "live.json"
    live.write_text(json.dumps(["desk"]))
    found = await cli(
        store_database, ledger_keys, capsys, "orphans", "--live-applications", str(live)
    )
    assert found == [{"application": "gone", "approved": 1, "pending": 1}]
    done = await cli(
        store_database,
        ledger_keys,
        capsys,
        "prune",
        "--application",
        "gone",
        "--as",
        "user:ops@example.com",
        "--reason",
        "removed",
    )
    assert sorted(d["status"] for d in done) == ["revoked", "withdrawn"]
    again = await cli(
        store_database,
        ledger_keys,
        capsys,
        "prune",
        "--application",
        "gone",
        "--as",
        "user:ops@example.com",
        "--reason",
        "removed",
    )
    assert again == []
    assert (
        await host.key_status("gone", "r1", "egress/host/api.example.com") == "revoked"
    )
    assert (
        await cli(
            store_database,
            ledger_keys,
            capsys,
            "orphans",
            "--live-applications",
            str(live),
        )
        == []
    )
    assert (
        await host.key_status("desk", "r1", "egress/host/api.example.com") == "pending"
    )


async def test_an_approval_in_the_app_reaches_a_host_on_another_connection(
    host: Ledger, store_database: str, ledger_keys: LedgerKeys
) -> None:
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=2))

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            await source.aclose()  # the pool lives on the app's own event loop

    async def identify(request: Request) -> str | None:
        return request.headers.get("x-test-user")

    app = approval_app(
        Ledger(PostgresEventStore(source, keys=ledger_keys), Policy()),
        identify,
        StaticRoles({"user:ops@example.com": ["operator"]}),
        ORIGIN,
        lifespan=lifespan,
    )
    headers = {"x-test-user": "user:ops@example.com"}
    with TestClient(app, base_url=ORIGIN, headers=headers) as client:
        item = next(
            i
            for i in client.get("/api/requests").json()["requests"]
            if i["application"] == "desk" and i["risk"] == "external"
        )
        decided = client.post(
            f"/api/requests/{item['id']}/decide",
            json={"outcome": "approve", "expected_version": item["version"]},
            headers={"origin": ORIGIN},
        )
        assert decided.json() == {"status": "approved"}
        grant = client.get("/api/grants").json()["grants"][0]["grant"]
        assert (
            await host.key_status("desk", "r1", "egress/host/api.example.com")
            == "approved"
        )
        client.post(
            f"/api/grants/{grant}/revoke",
            json={"reason": "x"},
            headers={"origin": ORIGIN},
        )
        assert (
            await host.key_status("desk", "r1", "egress/host/api.example.com")
            == "revoked"
        )
        assert client.get("/api/verify").json() == {"verified": True}


async def test_check_compares_the_ledger_with_a_manifest_and_never_decides(
    host: Ledger,
    store_database: str,
    ledger_keys: LedgerKeys,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "permissions.json"
    manifest.write_text(
        json.dumps({
            "requests": [
                {"key": "egress/host/<resource>"},
                {"key": "secrets/use/crm-api"},
            ]
        })
    )

    async def check(*resources: str):
        args = ["check", "--manifest", str(manifest), "--application", "desk"]
        for name in resources:
            args += ["--resource", name]
        code = await run(parser().parse_args(args), store_database, ledger_keys)
        return code, [json.loads(x) for x in capsys.readouterr().out.splitlines()]

    with pytest.raises(ValueError, match="pass --resource"):
        await check()
    code, found = await check("api.example.com")
    assert code == 1
    assert {(p["key"], p["problem"]) for p in found} == {
        ("egress/host/api.example.com", "not_approved"),
        ("secrets/use/crm-api", "not_approved"),
    }
    code, found = await check("other.example.com")
    assert {(p["key"], p["problem"]) for p in found} >= {
        ("egress/host/other.example.com", "not_approved"),
        ("egress/host/api.example.com", "unexpected"),
    }
    listed = await cli(
        store_database, ledger_keys, capsys, "list", "--application", "desk"
    )
    assert {r["status"] for r in listed} == {"pending"}  # check decided nothing
    credential = next(r for r in listed if r["risk"] == "credential")["request"]
    external = next(r for r in listed if r["risk"] == "external")["request"]
    for request, people in (
        (external, ["user:ops@example.com"]),
        (credential, ["user:ops@example.com", "user:ops2@example.com"]),
    ):
        for person in people:
            await cli(
                store_database, ledger_keys, capsys, "approve", request, "--as", person
            )
    done_code, done = await check("api.example.com")
    assert (done_code, done) == (0, [{"status": "matches"}])
