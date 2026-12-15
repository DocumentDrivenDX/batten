"""The headless browser on the Databricks host, against a stub browser binary.

Nothing here ran against a Databricks workspace or a real Chromium."""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import hashlib
import importlib.util
import os
import stat
import sys
from pathlib import Path

import pytest
from batten.browser import Limits
from batten.capabilities import Context, Proceed
from batten.chromium import BinaryPin, ChromiumConfig, SourceConfig
from batten.chromium.config import identity
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._browser import (
    BrowserOperator,
    browser_binding,
    check_browser,
    own_hosts,
)
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    NoCredentials,
    check_bindings,
)
from batten.hosting.databricks._composition import hosted_execution
from batten.permissions import PermissionsError, Store
from test_databricks_capabilities import (
    DurableStore,
    Provider,
    approve,
    deploy,
)
from test_databricks_jobs_deployment import Log

pytestmark = pytest.mark.skipif(not hasattr(os, "killpg"), reason="needs POSIX groups")


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


DECLARED = {
    "hooks": ["submit"],
    "browser": {"sources": [{"id": "brand"}], "formats": ["png"]},
}
OWN = ("my-app.example.cloud.databricks.com",)


def stub(directory: Path, probe_exit: int = 0) -> BinaryPin:
    path = directory / "chrome-headless-shell"
    path.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "if '--version' in sys.argv:\n    print('Google Chrome for Testing 1.2.3.4')\n"
        f"    sys.exit(0)\nif '--dump-dom' in sys.argv:\n    sys.exit({probe_exit})\n"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return BinaryPin(path, hashlib.sha256(path.read_bytes()).hexdigest())


def operator(pin: BinaryPin, suffix: str = "", **changes: object) -> BrowserOperator:
    source = SourceConfig(
        identity(pin, pin.sha256) + suffix,
        ("brand.example.com/public",),
        "ops",
        limits=Limits(refusal_floor_ms=1500),
    )
    config = ChromiumConfig(
        {"brand": source}, binary=pin.path, sha256=pin.sha256, own_hosts=OWN
    )
    allow = bool(changes.pop("allow_nosandbox", False))
    return BrowserOperator(dataclasses.replace(config, **changes), allow)


def test_the_apps_own_hosts_come_from_the_platform_variables() -> None:
    environ = {
        "DATABRICKS_HOST": "https://adb-1.azuredatabricks.net/",
        "DATABRICKS_APP_URL": "https://my-app-123.databricksapps.com",
    }
    assert own_hosts(environ) == (
        "adb-1.azuredatabricks.net",
        "my-app-123.databricksapps.com",
    )
    assert own_hosts({"DATABRICKS_HOST": "adb-1.azuredatabricks.net"}) == (
        "adb-1.azuredatabricks.net",
    )
    assert own_hosts({}) == ()


def test_a_declared_browser_needs_the_operators_binding(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="needs the operator's browser binding"):
        check_browser(True, None)
    check_browser(False, None)
    pin = stub(tmp_path)
    check_browser(True, operator(pin))


def test_the_binding_must_name_the_apps_own_hosts(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="own_hosts"):
        check_browser(True, operator(stub(tmp_path), own_hosts=()))


def test_no_sandbox_is_refused_unless_the_operator_approves_it(tmp_path: Path) -> None:
    pin = stub(tmp_path)
    with pytest.raises(ValueError, match="without the sandbox"):
        check_browser(True, operator(pin, "+nosandbox"))
    check_browser(True, operator(pin, "+nosandbox", allow_nosandbox=True))


async def test_the_binding_is_built_and_the_sandbox_state_is_audited(
    tmp_path: Path,
) -> None:
    log = Log()
    built = await browser_binding(operator(stub(tmp_path)), log)
    assert set(built.sources) == {"brand"} and log.frames == []
    other = tmp_path / "off"
    other.mkdir()
    pin = stub(other, probe_exit=1)
    built = await browser_binding(
        operator(pin, "+nosandbox", allow_nosandbox=True), log
    )
    assert built.sources["brand"].sandbox.endswith("+nosandbox")
    assert log.frames == [
        ("databricks-host", "browser:sandbox-off:brand", "approved by=ops")
    ]


async def test_refusal_alerts_are_written_to_the_audit_log(tmp_path: Path) -> None:
    log = Log()
    built = await browser_binding(operator(stub(tmp_path)), log)
    for _ in range(10):
        built.throttle.refused("brand")
    await asyncio.sleep(0.2)
    assert any(f[1] == "browser:alert:brand" for f in log.frames)


async def hook(
    call: OperationCall, context: Context, proceed: Proceed
) -> OperationOutcome:
    return await proceed()


def bindings(pin: BinaryPin, store: Store | None, browser: bool = True):
    return DatabricksBindings(
        store, hooks={"submit": hook}, browser=operator(pin) if browser else None
    )


def test_a_declared_browser_without_the_operator_binding_is_refused(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, DECLARED)
    with pytest.raises(ValueError, match="browser binding"):
        check_bindings(deployment, bindings(stub(tmp_path), DurableStore(), False))


async def test_the_host_builds_the_browser_behind_the_ledger(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, DECLARED)
    store, log = DurableStore(), Log()
    ready = bindings(stub(tmp_path), store)
    args = (NoCredentials(), log, Provider())
    with pytest.raises(PermissionsError, match="permission_pending"):
        await hosted_execution(deployment, ready, *args)
    await approve(store, deployment)
    execution, _ = await hosted_execution(deployment, ready, *args)
    assert execution is not None


def test_the_probe_app_and_driver_are_well_formed() -> None:
    probes = Path(__file__).parents[2] / "scripts" / "probes"
    ast.parse((probes / "browser_app" / "app.py.template").read_text())
    spec = importlib.util.spec_from_file_location(
        "browser_probe", probes / "browser_probe.py"
    )
    assert spec is not None and spec.loader is not None
    browser_probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(browser_probe)
    text = browser_probe.app_yaml("ab" * 32, "https://example.invalid/b.zip", "")
    assert text.startswith("command:") and '"https://example.invalid/b.zip"' in text
    with pytest.raises(SystemExit, match="ashlar-dev"):
        browser_probe.cli("apps", "list", profile="erg-prod")
