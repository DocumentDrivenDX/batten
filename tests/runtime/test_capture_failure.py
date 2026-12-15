"""When the host cannot record a capability call first, the provider is not called; when it
cannot record how a change ended, the caller is told the change is uncertain."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from batten.capabilities import (
    EgressBinding,
    GovernedBindingConfig,
    HostCapabilities,
    SecretsBinding,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import GovernedError
from batten.governed.sqlite import SqliteCatalog
from batten.network.egress import Caps, EgressError, RawResponse
from batten.secrets.cloudflare import CloudflareSecretSource

TABLE = "main.sales.invoices"
HOST = "api.example.com"
SETTINGS = {
    "secrets": [{"purpose": "crm-api", "description": "CRM token"}],
    "connections": [
        {
            "id": "crm",
            "host": HOST,
            "methods": ["GET", "POST"],
            "auth": {"secret": {"purpose": "crm-api"}},
        }
    ],
    "governed_data": {
        "sources": [{"id": "invoices", "table": TABLE, "access": "write"}]
    },
}


class Gate:
    def scope_active(self, scope: ExecutionScope) -> bool:
        return True


class Capture:
    """Takes frames until one whose status contains `lose`."""

    def __init__(self, lose: str) -> None:
        self.lose, self.statuses = lose, list[str]()

    async def capture(self, actor, operation, invocation, status, mutation) -> None:
        if self.lose in status:
            raise RuntimeError("capture is down")
        self.statuses.append(status)


class Transport:
    def __init__(self) -> None:
        self.calls = 0

    async def send(self, **_: object) -> RawResponse:
        self.calls += 1
        return RawResponse(200, {}, b"ok")


class Tokens:
    async def credential(self, actor: Actor) -> str:
        return "tok-sam"


def build(tmp_path: Path, lose: str):
    catalog = SqliteCatalog(tmp_path / "catalog.sqlite3", {"tok-sam": {TABLE: "write"}})
    catalog.create_table(TABLE, "id TEXT PRIMARY KEY")
    transport = Transport()
    caps = HostCapabilities(
        Gate(),
        Capture(lose),
        SETTINGS,
        secrets=SecretsBinding(
            {"crm-api": "CRM"},
            CloudflareSecretSource(SimpleNamespace(CRM="fabricated-token")),
        ),
        egress=EgressBinding(
            transport,
            Caps(
                approved_hosts=frozenset({HOST}),
                secret_hosts={"crm-api": frozenset({HOST})},
            ),
        ),
        governed=GovernedBindingConfig(catalog, Tokens()),
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")
    return caps.context(scope), transport


def stored(tmp_path: Path) -> int:
    with sqlite3.connect(tmp_path / "catalog.sqlite3") as db:
        ((table,),) = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return int(db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0])


@pytest.mark.parametrize(
    ("lose", "code", "rows"),
    [("started", "audit_unavailable", 0), ("ok", "uncertain", 1)],
)
async def test_a_governed_write(
    tmp_path: Path, lose: str, code: str, rows: int
) -> None:
    context, _ = build(tmp_path, lose)
    with pytest.raises(GovernedError) as refused:
        await context.catalog().source("invoices").insert({"id": "inv-1"})
    assert refused.value.code == code
    assert stored(tmp_path) == rows


@pytest.mark.parametrize(
    ("lose", "method", "code", "calls"),
    [
        ("started", "POST", "audit_unavailable", 0),
        ("200", "POST", "uncertain", 1),
        ("200", "GET", "audit_unavailable", 1),
    ],
)
async def test_an_outgoing_request(
    tmp_path: Path, lose: str, method: str, code: str, calls: int
) -> None:
    context, transport = build(tmp_path, lose)
    with pytest.raises(EgressError) as refused:
        await context.egress().connection("crm").request(method, "/x")
    assert refused.value.code == code and transport.calls == calls
