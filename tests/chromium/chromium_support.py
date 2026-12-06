"""Stub browsers and tiny helpers for the default-tier chromium tests."""

import hashlib
import stat
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from batten.browser import Job
from batten.chromium import BinaryPin

SANDBOX = "chrome-headless-shell/1.2.3.4/0123456789abcdef/sandbox"


def stub(
    directory: Path,
    body: str,
    version: str = "Google Chrome for Testing 1.2.3.4",
    probe_exit: int = 0,
) -> BinaryPin:
    """An executable script standing in for the browser. `--version` prints a version line,
    and `--dump-dom` (the sandbox probe) exits with `probe_exit`."""
    path = directory / "chrome-headless-shell"
    path.write_text(
        f"#!{sys.executable}\nimport os, sys, time\n"
        f"if '--version' in sys.argv:\n    print({version!r}); sys.exit(0)\n"
        f"if '--dump-dom' in sys.argv:\n    sys.exit({probe_exit})\n"
        f"{body}"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return BinaryPin(path, hashlib.sha256(path.read_bytes()).hexdigest())


def job(**changes: Any) -> Job:
    base = Job(
        "job-1",
        "https://brand.example.com/public/x",
        "png",
        (800, 600),
        5000,
        1 << 30,
        1 << 20,
        50,
        5,
        "inproc-connect-v1",
        SANDBOX,
        "renderer-v1",
        ("brand.example.com/public",),
    )
    return replace(base, **changes)


def require_browser() -> BinaryPin:
    """The newest `chrome-headless-shell` in the Playwright cache that `ci.yml` installs, pinned
    to the digest computed here so the pin check runs; skips the module when there is none.
    (The boundary check forbids reading the environment, even in tests;
    `python -m batten.chromium.qualify BINARY` takes any path.)"""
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
