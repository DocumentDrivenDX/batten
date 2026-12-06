"""Real `chrome-headless-shell` against the loopback fixture. Nightly; needs a browser binary
(the Playwright cache) and the `openssl` command."""

import time
from dataclasses import replace

import pytest
from batten.browser import (
    BrowserError,
    Declaration,
    Limits,
    SourceBinding,
    SourceSpec,
    Throttle,
    create_browser,
)
from batten.browser.conformance import unqualified
from batten.chromium import (
    BinaryPin,
    ChromiumConfig,
    SourceConfig,
    build_browser_binding,
)
from batten.chromium.config import identity
from batten.chromium.qualify import (
    FIXTURE_HOST,
    Plan,
    _job,
    make_sandbox,
    new_fixture,
    run_case,
    run_cases,
)
from chromium_support import require_browser

pytestmark = pytest.mark.integration
PIN = require_browser()


@pytest.fixture
async def fixture():
    fx = new_fixture()
    await fx.start()
    yield fx
    await fx.stop()


async def test_every_catalogue_case_ends_as_the_catalogue_permits(fixture):
    results = await run_cases(make_sandbox(PIN, fixture), fixture)
    assert unqualified(results) == []


async def test_a_pin_mismatch_stops_a_real_render(fixture):
    sandbox = make_sandbox(BinaryPin(PIN.path, "0" * 64), fixture)
    with pytest.raises(BrowserError):
        await sandbox.render(_job(Plan("x", "/public/ok")))


async def test_a_refusal_through_the_client_takes_at_least_the_floor(fixture):
    source = SourceBinding(
        make_sandbox(PIN, fixture),
        sandbox="qualify",
        profile="renderer-v1",
        proxy="inproc-connect-v1",
        hosts=(f"{FIXTURE_HOST}/public",),
        approved_by="ops",
        limits=Limits(refusal_floor_ms=1000),
    )
    browser = create_browser(
        Declaration((SourceSpec("brand"),)), {"brand": source}, {}, Throttle()
    )
    started = time.monotonic()
    with pytest.raises(BrowserError) as error:
        await browser.source("brand").render(
            format="png", path="/public/case/blocked-image"
        )
    assert error.value.code == "egress_refused"
    assert time.monotonic() - started >= 1.0


async def test_a_binding_built_from_configuration_renders(fixture):
    config = ChromiumConfig(
        {},
        binary=PIN.path,
        sha256=PIN.sha256,
        resolver=fixture.resolver,
        dialer=fixture.dialer,
        spki=fixture.spki,
    )
    sources = {
        "brand": SourceConfig(
            identity(PIN, PIN.sha256),
            (f"{FIXTURE_HOST}/public",),
            "ops",
            limits=Limits(refusal_floor_ms=1000),
        )
    }
    binding = build_browser_binding(replace(config, sources=sources))
    browser = create_browser(
        Declaration((SourceSpec("brand"),)), binding.sources, {}, binding.throttle
    )
    page = await browser.source("brand").render(format="png", path="/public/ok")
    assert page.data.startswith(b"\x89PNG")
    pdf = await browser.source("brand").render(format="pdf", path="/public/ok")
    assert pdf.data.startswith(b"%PDF-")


async def test_a_redirect_to_an_unapproved_public_host_is_refused(fixture):
    fixture.resolver.table["other.example.com"] = [["93.184.216.35"]]
    plan = Plan("redirect-public", "/public/redirect-public")
    assert await run_case(make_sandbox(PIN, fixture), fixture, plan) == "refused"
    assert "other.example.com" not in fixture.resolver.calls
