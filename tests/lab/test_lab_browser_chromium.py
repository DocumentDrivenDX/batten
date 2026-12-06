"""The lab's browser test, unchanged, against the Chromium provider instead of the fake
sandbox. Nightly: needs a `chrome-headless-shell` binary and the `openssl` command."""

import hashlib
from pathlib import Path

import pytest
import test_lab_features as features
from batten.browser import Limits
from batten.chromium import (
    BinaryPin,
    ChromiumConfig,
    SourceConfig,
    build_browser_binding,
)
from batten.chromium._fixture import PUBLIC
from batten.chromium.config import identity
from batten.chromium.qualify import new_fixture
from conftest import OPERATOR

pytestmark = pytest.mark.integration

# The same test function, collected here so it runs with this module's `bindings` fixture.
test_the_browser_renders_an_approved_source = (
    features.test_the_browser_renders_an_approved_source
)


def _find() -> BinaryPin:
    caches = (
        Path.home() / ".cache/ms-playwright",
        Path.home() / "Library/Caches/ms-playwright",
    )
    found = sorted(
        p
        for c in caches
        for p in c.glob("chromium_headless_shell-*/*/chrome-headless-shell")
    )
    if not found:
        pytest.skip("no chrome-headless-shell binary", allow_module_level=True)
    return BinaryPin(found[-1], hashlib.sha256(found[-1].read_bytes()).hexdigest())


PIN = _find()


@pytest.fixture
async def bindings(bindings):
    brw = OPERATOR["browser"]
    fx = new_fixture()
    await fx.start()
    fx.resolver.table[brw["hosts"][0]] = [[PUBLIC]]
    source = SourceConfig(
        identity(PIN, PIN.sha256),
        tuple(brw["hosts"]),
        brw["approved_by"],
        limits=Limits(refusal_floor_ms=1000),
    )
    config = ChromiumConfig(
        {"brand": source},
        binary=PIN.path,
        sha256=PIN.sha256,
        resolver=fx.resolver,
        dialer=fx.dialer,
        spki=fx.spki,
    )
    yield {**bindings, "browser": build_browser_binding(config)}
    await fx.stop()
