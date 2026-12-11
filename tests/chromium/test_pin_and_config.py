import dataclasses
import hashlib
import os
import sys

import pytest
from batten.browser import BrowserError, Limits
from batten.chromium import (
    BinaryPin,
    ChromiumConfig,
    SourceConfig,
    build_browser_binding,
)
from batten.chromium._pin import platform_key, recorded_digest
from batten.chromium.config import identity, source_from
from chromium_support import stub

pytestmark = pytest.mark.skipif(not hasattr(os, "killpg"), reason="needs POSIX groups")


# Taken from the INFO line of the Databricks Apps run on 2026-12-10, not from the network.
PINNED = {"linux64": "b133931445d6038cf0a929f82b9b8f10b67904366df54d294c09affcdd0bda61"}


def test_the_recorded_pin_is_a_placeholder_that_fails_closed(tmp_path):
    assert recorded_digest("mac-x64") == "PLACEHOLDER"
    pin = stub(tmp_path, "")
    with pytest.raises(BrowserError) as error:
        BinaryPin(pin.path, recorded_digest("mac-x64")).verify()
    assert error.value.code == "unavailable"


def test_a_binary_is_used_only_when_it_matches_its_pin(tmp_path):
    pin = stub(tmp_path, "")
    assert pin.verify() == pin.sha256
    with pytest.raises(BrowserError):
        BinaryPin(pin.path, "0" * 64).verify()
    with pytest.raises(BrowserError):
        BinaryPin(tmp_path / "missing", "0" * 64).verify()


def test_a_changed_binary_is_noticed(tmp_path):
    pin = stub(tmp_path, "")
    pin.verify()
    pin.path.write_text(pin.path.read_text() + "# changed\n")
    with pytest.raises(BrowserError):
        pin.verify()


def source_for(pin: BinaryPin, **changes) -> SourceConfig:
    base = SourceConfig(
        identity(pin, pin.sha256),
        ("brand.example.com/public",),
        "ops",
        limits=Limits(refusal_floor_ms=1000),
    )
    return dataclasses.replace(base, **changes)


def config(pin: BinaryPin, sources, **changes) -> ChromiumConfig:
    return ChromiumConfig(sources, binary=pin.path, sha256=pin.sha256, **changes)


def refused(config_: ChromiumConfig, code: str):
    with pytest.raises(BrowserError) as error:
        build_browser_binding(config_)
    assert error.value.code == code


def test_a_matching_binding_is_built_with_the_computed_strings(tmp_path):
    pin = stub(tmp_path, "")
    binding = build_browser_binding(config(pin, {"brand": source_for(pin)}))
    approved = binding.sources["brand"]
    assert (
        approved.sandbox.startswith("chrome-headless-shell/1.2.3.4/")
        and approved.profile == "renderer-v1"
    )
    assert approved.proxy == "inproc-connect-v1" and approved.approved_by == "ops"


@pytest.mark.parametrize(
    "change",
    [
        {"sandbox": "gvisor"},
        {"profile": "renderer-v2"},
        {"proxy": "elsewhere:3128"},
        {"hosts": ()},
        {"hosts": ("127.0.0.1",)},
        {"hosts": ("localhost",)},
    ],
)
def test_a_binding_that_claims_other_strings_or_hosts_is_refused(tmp_path, change):
    pin = stub(tmp_path, "")
    refused(config(pin, {"brand": source_for(pin, **change)}), "unknown_source")


def test_the_hosts_own_name_is_refused(tmp_path):
    pin = stub(tmp_path, "")
    sources = {"brand": source_for(pin, hosts=("apps.example.com",))}
    refused(config(pin, sources, own_hosts=("apps.example.com",)), "unknown_source")


def test_a_refusal_floor_below_the_resolver_cap_is_refused(tmp_path):
    pin = stub(tmp_path, "")
    source = source_for(pin, limits=Limits(refusal_floor_ms=100))
    refused(config(pin, {"brand": source}), "invalid_request")


def test_an_unpinned_or_missing_browser_does_not_build(tmp_path):
    pin = stub(tmp_path, "")
    sources = {"brand": source_for(pin)}
    refused(ChromiumConfig(sources, binary=pin.path), "unavailable")  # placeholder pin
    refused(ChromiumConfig(sources), "unavailable")  # no binary
    refused(config(BinaryPin(tmp_path / "gone", pin.sha256), sources), "unavailable")


def test_the_browser_sandbox_must_start_unless_no_sandbox_is_approved(tmp_path):
    pin = stub(tmp_path, "", probe_exit=1)
    plain = source_for(pin)
    refused(config(pin, {"brand": plain}), "unknown_source")
    approved = source_for(pin, sandbox=plain.sandbox + "+nosandbox")
    binding = build_browser_binding(config(pin, {"brand": approved}))
    assert binding.sources["brand"].sandbox.endswith("+nosandbox")


def test_source_from_parses_an_operator_entry():
    parsed = source_from({
        "sandbox": "s", "hosts": ["a.example.com"], "approved_by": "ops",
        "formats": ["png"], "limits": {"wall_clock_ms": 20000},
    })  # fmt: skip
    assert parsed.limits.wall_clock_ms == 20000 and parsed.formats == {"png"}
    with pytest.raises(BrowserError):
        source_from({"limits": {"nonsense": 1}})


def test_concurrency_times_memory_must_fit_the_budget(tmp_path):
    pin = stub(tmp_path, "")
    sources = {"brand": source_for(pin)}  # default ceiling 1 GiB
    refused(
        config(pin, sources, memory_budget_bytes=4 << 30), "invalid_request"
    )  # 8 x 1 GiB
    assert build_browser_binding(
        config(pin, sources, operator_concurrency=2, memory_budget_bytes=4 << 30)
    )


@pytest.mark.parametrize(
    ("system", "machine", "key"),
    [
        ("linux", "x86_64", "linux64"),
        ("linux", "aarch64", "linux-arm64"),
        ("darwin", "arm64", "mac-arm64"),
        ("darwin", "x86_64", "mac-x64"),
    ],
)
def test_each_platform_has_its_own_pin_key(monkeypatch, system, machine, key):
    monkeypatch.setattr("sys.platform", system)
    monkeypatch.setattr("platform.machine", lambda: machine)
    assert platform_key() == key
    assert recorded_digest(key) == PINNED.get(key, "PLACEHOLDER")


def test_the_start_up_check_gives_the_browser_its_supplied_libraries(tmp_path):
    pin = stub(tmp_path, "")
    pin.path.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        "if '--version' in sys.argv:\n"
        "    print('Google Chrome for Testing 1.2.3.4'); sys.exit(0)\n"
        "sys.exit(0 if os.environ.get('LD_LIBRARY_PATH') == '/supplied' else 127)\n"
    )
    pin = BinaryPin(pin.path, hashlib.sha256(pin.path.read_bytes()).hexdigest())
    sources = {"brand": source_for(pin)}
    refused(config(pin, sources), "unknown_source")
    refused(config(pin, sources, libraries="/other"), "unknown_source")
    assert build_browser_binding(config(pin, sources, libraries="/supplied"))


def test_identity_gives_version_of_its_own_libraries(tmp_path):
    """A real ELF binary fails at the dynamic linker, before main(), so `--version` itself
    needs the supplied libraries: identity() must thread them through to version_of()."""
    path = tmp_path / "chrome-headless-shell"
    path.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        "if os.environ.get('LD_LIBRARY_PATH') != '/supplied':\n"
        "    sys.exit(127)\n"
        "print('Google Chrome for Testing 1.2.3.4')\n"
    )
    path.chmod(path.stat().st_mode | 0o111)
    pin = BinaryPin(path, hashlib.sha256(path.read_bytes()).hexdigest())
    assert identity(pin, pin.sha256).startswith("chrome-headless-shell/unknown/")
    assert identity(pin, pin.sha256, "/other").startswith(
        "chrome-headless-shell/unknown/"
    )
    assert identity(pin, pin.sha256, "/supplied").startswith(
        "chrome-headless-shell/1.2.3.4/"
    )
