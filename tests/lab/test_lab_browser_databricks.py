"""The lab's browser test against the Chromium provider as the Databricks host builds it
(`browser_binding`: scrubbed child, host hardening, audited alerts). Nightly: needs a
`chrome-headless-shell` binary and the `openssl` command. This is the local-machine tier of
the Databricks qualification; the workspace run is `scripts/probes/browser_probe.py`."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
import test_lab_features as features
from batten.browser import Limits
from batten.chromium import ChromiumConfig, SourceConfig
from batten.chromium._fixture import PUBLIC
from batten.chromium.config import identity
from batten.chromium.qualify import new_fixture
from batten.contracts import Actor
from batten.hosting.databricks._browser import BrowserOperator, browser_binding
from conftest import OPERATOR
from test_lab_browser_chromium import PIN

pytestmark = pytest.mark.integration

test_the_browser_renders_an_approved_source = (
    features.test_the_browser_renders_an_approved_source
)


class Frames:
    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        return None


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
        own_hosts=("my-app.example.cloud.databricks.com",),
        resolver=fx.resolver,
        dialer=fx.dialer,
        spki=fx.spki,
    )
    built = await browser_binding(BrowserOperator(config), Frames())
    yield {**bindings, "browser": built}
    await fx.stop()
