"""The public-fetch connection under the permission ledger: one `egress/public/<id>` request,
its rate narrowed by the approver, and revocation that stops the next fetch."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.capabilities import (
    EgressBinding,
    HostCapabilities,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.capabilities._browser import BrowserWiring
from batten.capabilities._declared import parse_declared
from batten.capabilities._permissions import _public
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.network.egress import Caps, EgressError, RawResponse
from batten.network.egress.address import PUBLIC_ONLY
from batten.permissions import Approver, Item, Ledger, PermissionsError, Policy
from batten.permissions.sqlite import SqliteEventStore

SHA = "a" * 64
OPS = Approver("ops", frozenset({"operator"}))
KEY = "egress/public/pages"
SETTINGS = {
    "connections": [
        {
            "id": "pages",
            "public": {"per_minute": 5},
            "methods": ["GET"],
            "limits": {"response_bytes": 2_000_000},
        }
    ]
}


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status, mutation))


class Transport:
    address_policy = PUBLIC_ONLY

    def __init__(self):
        self.calls = []

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return RawResponse(200, {}, b"ok")

    def isolated(self):
        return self


def scope():
    return ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")


def test_the_request_shows_the_approver_any_public_host_get_and_the_rate():
    (draft,) = permission_drafts(SETTINGS)
    assert (draft.key, draft.required, draft.risk) == (KEY, True, "external")
    assert draft.params == {
        "hosts": "any public host",
        "port": 443,
        "methods": ["GET"],
        "sends": "URL path and query, and values of the allowed headers up to 256 characters each, chosen by the application; any secret it may read can leave this way",
        "per_minute": 5,
        "response_bytes": 2_000_000,
    }


async def _host(tmp_path: Path, transport, capture, conditions=None, approve=True):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    (request,) = await ledger.submit(
        "desk", "r1", SHA, permission_drafts(SETTINGS), requested_by="author"
    )
    if approve:
        await ledger.decide(
            request.id,
            "approve",
            OPS,
            decision_id="d1",
            expected_version=1,
            conditions=conditions,
        )
    grants = await ledger.grants("desk", "r1")
    caps = HostCapabilities(
        Gate(),
        capture,
        SETTINGS,
        egress=EgressBinding(transport, Caps(public_fetch={"pages": 600})),
        permissions=PermissionBindingConfig(ledger, "desk", "r1", grants),
    )
    return ledger, request, caps


async def test_nothing_is_fetched_until_the_operator_approves(tmp_path: Path):
    with pytest.raises(PermissionsError) as pending:
        await _host(tmp_path, Transport(), Capture(), approve=False)
    assert pending.value.code == "permission_pending"


async def test_the_binding_cannot_approve_it_only_the_ledger_can(tmp_path: Path):
    transport, capture = Transport(), Capture()
    _, _, caps = await _host(tmp_path, transport, capture)
    pages = caps.context(scope()).egress().connection("pages")
    assert (await pages.fetch("https://docs.example.org/a?q=1")).status == 200
    assert transport.calls[0]["host"] == "docs.example.org"
    assert ("egress:pages", "GET 200 host=docs.example.org", False) in capture.frames
    assert not any("q=1" in status for _, status, _ in capture.frames)


async def test_the_approver_may_lower_the_rate(tmp_path: Path):
    transport = Transport()
    _, _, caps = await _host(tmp_path, transport, Capture(), {"per_minute": 2})
    pages = caps.context(scope()).egress().connection("pages")
    await pages.fetch("https://docs.example.org/")
    await (
        caps
        .context(scope())
        .egress()
        .connection("pages")
        .fetch("https://docs.example.org/")
    )
    with pytest.raises(EgressError, match="rate_limited"):
        await pages.fetch("https://docs.example.org/")
    assert len(transport.calls) == 2


@pytest.mark.parametrize("rate", [6, 0, -1, 2.5, True])
async def test_the_approver_cannot_raise_the_rate_or_write_a_rate_that_is_not_one(
    tmp_path: Path, rate
):
    with pytest.raises(PermissionsError) as refused:
        await _host(tmp_path, Transport(), Capture(), {"per_minute": rate})
    assert refused.value.code == "invalid_request"


@pytest.mark.parametrize("rate", [0, -1, 2.5, True, "5", None])
def test_a_stored_rate_that_is_not_a_positive_integer_approves_nothing(rate):
    (spec,) = parse_declared(SETTINGS).connections
    item = Item(KEY, True, "approved", "r", params={"per_minute": rate})
    assert _public({KEY: item}, parse_declared(SETTINGS)) == {}
    good = Item(KEY, True, "approved", "r", params={"per_minute": 4})
    assert _public({KEY: good}, parse_declared(SETTINGS)) == {spec.id: 4}


def test_a_browser_source_cannot_render_through_the_public_connection():
    wiring = BrowserWiring(
        {"sources": [{"id": "brand", "connection": "pages"}]},
        None,
        parse_declared(SETTINGS).connections,
        Gate(),
        Capture(),
    )
    assert "pages" not in wiring._links


async def test_revoking_stops_the_next_fetch_before_the_wire(tmp_path: Path):
    transport = Transport()
    ledger, request, caps = await _host(tmp_path, transport, Capture())
    pages = caps.context(scope()).egress().connection("pages")
    await pages.fetch("https://docs.example.org/")
    await ledger.revoke(ledger._state.granted[request.id], "audit finding", OPS)
    with pytest.raises(EgressError, match="permission_denied"):
        await pages.fetch("https://docs.example.org/")
    assert len(transport.calls) == 1
