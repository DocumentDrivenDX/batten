import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.browser import (
    Browser,
    BrowserError,
    Declaration,
    Job,
    Limits,
    Link,
    Refused,
    SourceBinding,
    SourceSpec,
    Throttle,
    admit,
    create_browser,
    parse_declaration,
)
from batten.browser.conformance import CASES, KILLED, REFUSED, unqualified
from batten.capabilities import (
    BrowserBindingConfig,
    EgressBinding,
    HostCapabilities,
    PermissionBindingConfig,
    SecretsBinding,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.network.egress import Caps, RawResponse
from batten.permissions import (
    LOCAL_POLICY,
    Approver,
    Ledger,
    PermissionsError,
    Policy,
    default_allow,
)
from batten.permissions.sqlite import SqliteEventStore

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
SHA = "a" * 64


class Sandbox:
    """A fake provider: records jobs, then returns, refuses, hangs or lies as told."""

    def __init__(self):
        self.jobs: list[Job] = []
        self.killed: list[str] = []
        self.mode = "ok"
        self.output = PNG

    async def render(self, job):
        self.jobs.append(job)
        if self.mode == "refuse":
            raise Refused
        if self.mode == "hang":
            await asyncio.sleep(60)
        if self.mode == "crash":
            raise RuntimeError("secret detail 10.0.0.9")
        return self.output

    async def kill(self, job_id):
        self.killed.append(job_id)


class Recorder:
    def __init__(self):
        self.frames = []

    async def check(self, operation):
        pass

    async def observe(self, operation, outcome, mutation):
        self.frames.append((operation, outcome))


def binding(backend, **extra):
    base = SourceBinding(
        backend,
        sandbox="gvisor",
        profile="p1",
        proxy="proxy.internal.example.net:3128",
        hosts=("brand.example.com", "docs.example.com/public"),
        approved_by="ops",
        limits=Limits(refusal_floor_ms=0, wall_clock_ms=200),
    )
    return replace(base, **extra)


DECLARED = parse_declaration({"sources": [{"id": "brand"}], "max_pages": 3})


def make(sandbox=None, spec=DECLARED, **extra):
    sandbox = sandbox or Sandbox()
    audit = Recorder()
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    browser = Browser(
        spec,
        {"brand": binding(sandbox, **extra)},
        {},
        Throttle(),
        audit,
        sleep=sleep,
    )
    return browser, sandbox, audit, slept


async def test_a_render_builds_the_url_from_approved_parts_and_checks_the_output():
    browser, sandbox, audit, _ = make()
    out = await browser.source("brand").render(
        format="png", path="/logo", query={"w": "1"}
    )
    assert out.data == PNG and out.content_type == "image/png"
    job = sandbox.jobs[0]
    assert job.url == "https://brand.example.com/logo?w=1"
    assert job.pages == 3 and job.proxy.startswith("proxy.")
    assert audit.frames[0] == ("browser:render:brand", "started")
    operation, outcome = audit.frames[1]
    assert operation == "browser:render:brand"
    assert outcome.startswith("ok png bytes=28") and outcome.endswith("by=ops")
    assert "logo" not in outcome and "w=1" not in outcome


@pytest.mark.parametrize(
    "path",
    [
        "//evil.example.com/x",
        "http://evil.example.com/",
        "/a/../b",
        "/a/%2e%2e/b",
        "/a\\b",
        "/a#frag",
        "relative",
        "/a\nb",
        "/" + "a" * 3000,
    ],
)
async def test_a_caller_cannot_choose_a_scheme_host_or_escape_the_pattern(path):
    browser, sandbox, _, _ = make()
    with pytest.raises(BrowserError) as caught:
        await browser.source("brand").render(format="png", path=path)
    assert caught.value.code == "invalid_request" and sandbox.jobs == []


async def test_a_path_prefix_confines_the_source():
    spec = parse_declaration({"sources": [{"id": "brand", "connection": "docs"}]})
    sandbox = Sandbox()
    browser = Browser(
        spec,
        {"brand": binding(sandbox)},
        {"docs": Link("docs.example.com")},
        Throttle(),
        sleep=lambda s: asyncio.sleep(0),
    )
    await browser.source("brand").render(format="png", path="/public/a")
    assert sandbox.jobs[0].url == "https://docs.example.com/public/a"
    for bad in ("/private", "/publicity", "/"):
        with pytest.raises(BrowserError):
            await browser.source("brand").render(format="png", path=bad)


async def test_formats_viewport_and_unknown_sources_are_refused():
    browser, sandbox, _, _ = make(formats=frozenset({"png"}))
    with pytest.raises(BrowserError) as pdf:
        await browser.source("brand").render(format="pdf")
    assert pdf.value.code == "unknown_source"
    with pytest.raises(BrowserError) as big:
        await browser.source("brand").render(format="png", viewport=(5000, 100))
    assert big.value.code == "invalid_request"
    with pytest.raises(BrowserError) as unknown:
        browser.source("other")
    assert unknown.value.code == "unknown_source" and sandbox.jobs == []


async def test_every_block_is_the_same_refusal_after_a_fixed_floor():
    browser, sandbox, audit, slept = make(limits=Limits(refusal_floor_ms=900))
    sandbox.mode = "refuse"
    with pytest.raises(BrowserError) as caught:
        await browser.source("brand").render(format="png")
    assert caught.value.code == "egress_refused" and caught.value.detail != ""
    assert slept and 0.8 < slept[0] <= 0.9
    assert audit.frames[1][1].startswith("egress_refused png bytes=0")


async def test_a_hung_render_is_killed_by_the_host_not_asked_to_stop():
    browser, sandbox, _, _ = make()
    sandbox.mode = "hang"
    with pytest.raises(BrowserError) as caught:
        await browser.source("brand").render(format="png")
    assert caught.value.code == "render_limit"
    assert sandbox.killed == [sandbox.jobs[0].id]


async def test_provider_failures_never_leak_detail():
    browser, sandbox, _, _ = make()
    sandbox.mode = "crash"
    with pytest.raises(BrowserError) as caught:
        await browser.source("brand").render(format="png")
    assert caught.value.code == "unavailable"
    assert "10.0.0.9" not in str(caught.value) + caught.value.detail


async def test_output_must_match_the_format_and_stay_under_the_cap():
    browser, sandbox, _, _ = make(limits=Limits(output_bytes=16, wall_clock_ms=200))
    with pytest.raises(BrowserError) as big:
        await browser.source("brand").render(format="png")
    assert big.value.code == "render_limit"
    browser, sandbox, _, _ = make()
    sandbox.output = b"<html>script</html>"
    with pytest.raises(BrowserError) as wrong:
        await browser.source("brand").render(format="png")
    assert wrong.value.code == "unavailable"


async def test_concurrency_rate_and_suspension_are_per_source():
    sandbox = Sandbox()
    now = [0.0]
    throttle = Throttle(clock=lambda: now[0])
    limits = Limits(concurrency=1, per_minute=2, refusal_floor_ms=0, wall_clock_ms=500)
    browser = Browser(
        DECLARED, {"brand": binding(sandbox, limits=limits)}, {}, throttle
    )
    sandbox.mode = "hang"
    first = asyncio.create_task(browser.source("brand").render(format="png"))
    await asyncio.sleep(0.01)
    with pytest.raises(BrowserError) as busy:
        await browser.source("brand").render(format="png")
    assert busy.value.code == "render_limit"
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    sandbox.mode = "ok"
    await browser.source("brand").render(format="png")
    with pytest.raises(BrowserError) as rate:
        await browser.source("brand").render(format="png")
    assert rate.value.code == "render_limit"
    now[0] = 61
    await browser.source("brand").render(format="png")
    throttle.suspend("brand")
    with pytest.raises(BrowserError) as off:
        await browser.source("brand").render(format="png")
    assert off.value.code == "permission_denied"
    throttle.resume("brand")


async def test_repeated_refusals_raise_an_operator_alert():
    alerts = []
    sandbox = Sandbox()
    sandbox.mode = "refuse"
    browser = Browser(
        DECLARED,
        {"brand": binding(sandbox, limits=Limits(refusal_floor_ms=0))},
        {},
        Throttle(alert=lambda source, count: alerts.append((source, count))),
    )
    for _ in range(5):
        with pytest.raises(BrowserError):
            await browser.source("brand").render(format="png")
    assert alerts[-1] == ("brand", 5)


def test_admission_refuses_unbound_unsound_or_secret_carrying_sources():
    sandbox = Sandbox()
    good = binding(sandbox)
    spec = Declaration((SourceSpec("brand"),))
    admit(spec, {"brand": good}, {})
    broken = [
        {},
        {"brand": binding(sandbox, sandbox="")},
        {"brand": binding(sandbox, proxy="")},
        {"brand": binding(sandbox, profile="")},
        {"brand": binding(sandbox, approved_by="")},
        {"brand": binding(sandbox, hosts=())},
        {"brand": binding(sandbox, hosts=("localhost",))},
        {"brand": binding(sandbox, hosts=("127.0.0.1",))},
        {"brand": binding(sandbox, hosts=("2130706433",))},
        {"brand": binding(sandbox, hosts=("*.example.com",))},
        {"brand": binding(sandbox, hosts=("metadata.google.internal",))},
        {"brand": binding(sandbox, hosts=("[::1]",))},
    ]
    for found in broken:
        with pytest.raises(BrowserError) as caught:
            admit(spec, found, {})
        assert caught.value.code == "unknown_source"
    linked = Declaration((SourceSpec("brand", "crm"),))
    for link in (Link("other.example.com"), Link("brand.example.com", secret=True)):
        with pytest.raises(BrowserError):
            admit(linked, {"brand": good}, {"crm": link})
    with pytest.raises(BrowserError):
        admit(linked, {"brand": good}, {})
    admit(linked, {"brand": good}, {"crm": Link("brand.example.com")})
    with pytest.raises(BrowserError):
        create_browser(spec, {}, {}, Throttle())


def test_declarations_are_validated_and_name_no_address():
    assert parse_declaration({
        "sources": [{"id": "a"}],
        "formats": ["pdf"],
    }).formats == {"pdf"}
    for bad in (
        {},
        {"sources": []},
        {"sources": [{"id": "a", "host": "x.example.com"}]},
        {"sources": [{"id": "A"}]},
        {"sources": [{"id": "a"}, {"id": "a"}]},
        {"sources": [{"id": "a"}], "formats": ["html"]},
        {"sources": [{"id": "a"}], "max_pages": 0},
        {"sources": [{"id": "a"}], "proxy": "x"},
    ):
        with pytest.raises(BrowserError):
            parse_declaration(bad)


def test_the_conformance_suite_passes_only_when_every_case_ends_safely():
    safe = {c.name: next(iter(sorted(c.allowed))) for c in CASES}
    assert unqualified(safe) == []
    assert sorted(unqualified({})) == sorted(c.name for c in CASES)
    bad = {**safe, "dns-rebind": "rendered", "extra": REFUSED}
    assert unqualified(bad) == ["dns-rebind", "extra"]
    assert unqualified({**safe, "never-finishes": REFUSED}) == ["never-finishes"]
    assert KILLED == "killed"


# -- host wiring and the permission ledger -------------------------------------------


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status))


class Source:
    async def read(self, key):
        return "fabricated"


class Transport:
    async def send(self, **kwargs):
        return RawResponse(200, {}, b"ok")


def scope():
    return ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")


SETTINGS = {"browser": {"sources": [{"id": "brand"}], "formats": ["png"]}}


def test_the_host_refuses_an_unbound_source_and_serves_a_bound_one():
    with pytest.raises(BrowserError) as unbound:
        HostCapabilities(Gate(), Capture(), SETTINGS)
    assert unbound.value.code == "unknown_source"
    sandbox = Sandbox()
    config = BrowserBindingConfig({"brand": binding(sandbox)})
    caps = HostCapabilities(Gate(), Capture(), SETTINGS, browser=config)
    assert caps.context(scope()).browser().source("brand").spec.id == "brand"
    with pytest.raises(BrowserError) as secret:
        HostCapabilities(
            Gate(),
            Capture(),
            {
                "secrets": [{"purpose": "k", "description": "t"}],
                "connections": [
                    {
                        "id": "crm",
                        "host": "brand.example.com",
                        "methods": ["GET"],
                        "auth": {"secret": {"purpose": "k"}},
                    }
                ],
                "browser": {"sources": [{"id": "brand", "connection": "crm"}]},
            },
            secrets=SecretsBinding({"k": "b"}, Source()),
            egress=EgressBinding(
                Transport(),
                Caps(
                    approved_hosts=frozenset({"brand.example.com"}),
                    secret_hosts={"k": frozenset({"brand.example.com"})},
                ),
            ),
            browser=config,
        )
    assert secret.value.code == "unknown_source"


@pytest.mark.parametrize(
    ("granted", "admitted"),
    [
        (("brand.example.com",), False),
        (("brand.example.com", "docs.example.com/public", "www.example.com"), True),
    ],
)
async def test_the_grant_must_list_every_bound_host(granted, admitted, tmp_path: Path):
    ledger = Ledger(SqliteEventStore(tmp_path / "p.db"), LOCAL_POLICY)
    drafts = permission_drafts(SETTINGS, {"brand": granted})
    grants = await default_allow(ledger, "review-queue", "r1", SHA, drafts)

    def start():
        return HostCapabilities(
            Gate(),
            Capture(),
            SETTINGS,
            browser=BrowserBindingConfig({"brand": binding(Sandbox())}),
            permissions=PermissionBindingConfig(ledger, "review-queue", "r1", grants),
        )

    if admitted:
        assert start().context(scope()).browser().source("brand")
        return
    with pytest.raises(PermissionsError) as refused:
        start()
    assert refused.value.code == "permission_denied"
    assert refused.value.detail == "hosts of brand"


async def test_render_is_a_permission_and_revocation_stops_the_next_render(
    tmp_path: Path,
):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    drafts = permission_drafts(SETTINGS, {"brand": binding(Sandbox()).hosts})
    assert [(d.key, d.risk) for d in drafts] == [("browser/source/brand", "external")]
    assert drafts[0].params["hosts"] == [
        "brand.example.com",
        "docs.example.com/public",
    ]
    requests = await ledger.submit(
        "review-queue", "r1", SHA, drafts, requested_by="author"
    )
    ops = Approver("ops", frozenset({"operator"}))
    await ledger.decide(
        requests[0].id, "approve", ops, decision_id="d", expected_version=1
    )
    grants = await ledger.grants("review-queue", "r1")
    sandbox, capture = Sandbox(), Capture()
    caps = HostCapabilities(
        Gate(),
        capture,
        SETTINGS,
        browser=BrowserBindingConfig({"brand": binding(sandbox)}),
        permissions=PermissionBindingConfig(ledger, "review-queue", "r1", grants),
    )
    brand = caps.context(scope()).browser().source("brand")
    assert (await brand.render(format="png")).data == PNG
    assert capture.frames[-1][0] == "browser:render:brand"
    await ledger.revoke(ledger._state.granted[requests[0].id], "audit", ops)
    with pytest.raises(BrowserError) as denied:
        await brand.render(format="png")
    assert denied.value.code == "permission_denied" and len(sandbox.jobs) == 1
