"""Operator configuration for the Chromium provider and the one function that turns it into
`BrowserBindingConfig`. The provider computes the identity strings; a binding that claims
different ones is refused, so a binding cannot lie about the binary it runs on."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path

from batten.browser import (
    BrowserError,
    Limits,
    SourceBinding,
    Throttle,
    host_ok,
    split_entry,
)
from batten.capabilities import BrowserBindingConfig

from . import _flags
from ._harden import harden_host
from ._pin import BinaryPin, recorded_digest, version_of
from ._policy import RESOLVER_CAP_MS, AddressPolicy, Resolver, SystemResolver
from ._proxy import Dialer
from ._reap import reap_stale
from ._sandbox import Attested, ChromiumSandbox, Resources

PROBE_SECONDS = 25
NOSANDBOX = _flags.NOSANDBOX


@dataclass(frozen=True)
class SourceConfig:
    """One approved source as the operator writes it."""

    sandbox: str
    hosts: tuple[str, ...]
    approved_by: str
    profile: str = _flags.PROFILE
    proxy: str = _flags.PROXY_KIND
    formats: frozenset[str] = frozenset({"png", "pdf"})
    limits: Limits = Limits()
    approved_at: str = ""


@dataclass(frozen=True)
class ChromiumConfig:
    """`binary` is the operator's path to `chrome-headless-shell`; `sha256` is its pin and
    defaults to the digest recorded in `pins.json` for this platform. A binary with no
    recorded digest is never used. The host does not read the environment for either."""

    sources: Mapping[str, SourceConfig]
    binary: Path | None = None
    sha256: str | None = None
    libraries: str | None = None
    deny: tuple[str, ...] = ()
    own_hosts: tuple[str, ...] = ()
    operator_concurrency: int = 8
    resolver: Resolver = field(default_factory=SystemResolver)
    dialer: Dialer | None = None
    spki: str | None = None
    resources: Resources = field(default_factory=Resources)
    selfcheck: bool = True
    memory_budget_bytes: int | None = None


def find_pin(config: ChromiumConfig) -> BinaryPin:
    if config.binary is None:
        raise BrowserError("unavailable", "no browser binary configured")
    return BinaryPin(config.binary, config.sha256 or recorded_digest())


def identity(pin: BinaryPin, digest: str, libraries: str | None = None) -> str:
    return (
        f"chrome-headless-shell/{version_of(pin.path, libraries)}/{digest[:16]}/sandbox"
    )


def sandbox_works(pin: BinaryPin, libraries: str | None = None) -> tuple[bool, int]:
    """Start the browser once with its sandbox on, scrubbed environment, throwaway profile.
    `libraries` is the operator's `LD_LIBRARY_PATH`, passed as a render passes it: a browser
    that needs supplied libraries cannot start without it. Returns whether it started and how
    long that took in milliseconds."""
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="batten-probe-") as scratch:
        try:
            done = subprocess.run(
                [
                    str(pin.path),
                    "--headless",
                    "--disable-gpu",
                    f"--user-data-dir={scratch}/p",
                    "--dump-dom",
                    "about:blank",
                ],
                env={
                    "HOME": scratch,
                    "TMPDIR": scratch,
                    "LANG": "C",
                    **({"LD_LIBRARY_PATH": libraries} if libraries else {}),
                },
                capture_output=True,
                timeout=PROBE_SECONDS,
                check=False,
                cwd=scratch,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False, 0
        return done.returncode == 0, int((time.monotonic() - began) * 1000)


def _check_source(
    name: str, source: SourceConfig, config: ChromiumConfig, expected: str
) -> bool:
    """True when the source wants the no-sandbox state; raises `unknown_source` on any lie."""
    nosandbox = source.sandbox == expected + _flags.NOSANDBOX
    entries = [split_entry(h) for h in source.hosts]
    own = set(config.own_hosts)
    if (
        source.sandbox not in {expected, expected + _flags.NOSANDBOX}
        or source.profile != _flags.PROFILE
        or source.proxy != _flags.PROXY_KIND
        or not entries
        or not all(host_ok(h) and h not in own for h, _ in entries)
    ):
        raise BrowserError("unknown_source", name)
    if source.limits.refusal_floor_ms < RESOLVER_CAP_MS:
        raise BrowserError("invalid_request", "refusal_floor_ms")
    return nosandbox


def _check_memory(config: ChromiumConfig) -> None:
    """Concurrent renders times their memory ceiling must fit the operator's budget, because a
    poll cannot stop a fast allocation from taking the whole container."""
    if config.memory_budget_bytes is None:
        return
    worst = max((s.limits.memory_bytes for s in config.sources.values()), default=0)
    if config.operator_concurrency * worst > config.memory_budget_bytes:
        raise BrowserError("invalid_request", "memory_budget")


def _check_floors(config: ChromiumConfig, launch_ms: int) -> None:
    """The client's floor starts before the browser launches, so a refusal that waits for
    DNS takes launch time plus the resolver cap; a floor below that tells refusals apart."""
    if any(
        s.limits.refusal_floor_ms < launch_ms + RESOLVER_CAP_MS
        for s in config.sources.values()
    ):
        raise BrowserError("invalid_request", "refusal_floor_ms")


def build_browser_binding(
    config: ChromiumConfig,
    throttle: Throttle | None = None,
) -> BrowserBindingConfig:
    """Verify the binary against its pin, compute the attested identity, refuse any source
    whose strings differ (or that wants the browser sandbox but cannot have it), and return
    one `SourceBinding` per source sharing a single `ChromiumSandbox` per sandbox mode."""
    if not hasattr(os, "killpg"):
        raise BrowserError("capability_unavailable", "platform")
    pin = find_pin(config)
    digest = pin.verify()
    reap_stale()
    expected = identity(pin, digest, config.libraries)
    modes = {
        name: _check_source(name, s, config, expected)
        for name, s in config.sources.items()
    }
    _check_memory(config)
    if config.selfcheck:
        works, launch_ms = sandbox_works(pin, config.libraries)
        if not works and not all(modes.values()):
            raise BrowserError(
                "unknown_source", next(n for n, m in modes.items() if not m)
            )
        _check_floors(config, launch_ms)
    harden_host()
    attested = Attested(frozenset({expected, expected + _flags.NOSANDBOX}))
    policy = AddressPolicy(config.deny)
    backends = {
        flag: ChromiumSandbox(
            pin,
            attested,
            config.resolver,
            policy,
            config.dialer,
            flag,
            config.libraries,
            config.spki,
            None,
            config.resources,
        )
        for flag in set(modes.values())
    }
    sources = {
        name: SourceBinding(
            backends[modes[name]],
            sandbox=s.sandbox,
            profile=s.profile,
            proxy=s.proxy,
            hosts=s.hosts,
            approved_by=s.approved_by,
            formats=s.formats,
            limits=s.limits,
            approved_at=s.approved_at,
        )
        for name, s in config.sources.items()
    }
    return BrowserBindingConfig(
        sources, throttle or Throttle(config.operator_concurrency)
    )


def _formats(value: object) -> frozenset[str]:
    if not isinstance(value, (list, tuple)):
        raise BrowserError("invalid_request", "formats")
    return frozenset(str(v) for v in value)


def source_from(data: Mapping[str, object]) -> SourceConfig:
    """Parse one `sources` entry of the operator file (`hosts` list, `limits` mapping)."""
    known = {f.name for f in fields(Limits)}
    limits = data.get("limits", {})
    if not isinstance(limits, Mapping) or not set(limits) <= known:
        raise BrowserError("invalid_request", "limits")
    hosts = data.get("hosts", ())
    return SourceConfig(
        sandbox=str(data.get("sandbox", "")),
        hosts=tuple(str(h) for h in hosts) if isinstance(hosts, (list, tuple)) else (),
        approved_by=str(data.get("approved_by", "")),
        profile=str(data.get("profile", "")),
        proxy=str(data.get("proxy", "")),
        formats=_formats(data.get("formats", ("png", "pdf"))),
        limits=Limits(**limits),
        approved_at=str(data.get("approved_at", "")),
    )


__all__ = [
    "NOSANDBOX",
    "ChromiumConfig",
    "SourceConfig",
    "build_browser_binding",
    "source_from",
]
