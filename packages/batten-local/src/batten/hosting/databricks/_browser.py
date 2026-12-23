"""The headless browser on a deployed Databricks host (CONTRACT-025, ADR-019).

The operator supplies a `ChromiumConfig`: the pinned `chrome-headless-shell` binary and its
sha256, the approved sources, and the hosts that must never be rendered. The host builds the
binding through `batten.chromium.build_browser_binding`, which scrubs the child environment
(the app's service-principal secret is in the host's, never in the browser's), hardens the
host process against a same-user read of its own environment, and refuses a binding whose
strings differ from the binary's.

The browser sandbox needs user namespaces or a setuid helper, which an Apps container may not
allow (`scripts/probes/browser_probe.py` tells the operator). Running without it is a state
the operator approves explicitly: the source's sandbox string ends `+nosandbox` and
`allow_nosandbox` is set. The host refuses to start for one without the other, and records an
audit frame `browser:sandbox-off:<source>` each time the binding is built."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from batten.browser import Throttle
from batten.capabilities import BrowserBindingConfig
from batten.chromium import ChromiumConfig, build_browser_binding
from batten.chromium.config import NOSANDBOX
from batten.contracts import Actor, Observations

HOST_ACTOR = Actor("databricks-host", kind="service")


@dataclass(frozen=True)
class BrowserOperator:
    """What the operator decides for the browser. `allow_nosandbox` is the explicit approval
    to run Chromium without its own sandbox, for sources whose sandbox string says so."""

    chromium: ChromiumConfig
    allow_nosandbox: bool = False


def own_hosts(environ: Mapping[str, str]) -> tuple[str, ...]:
    """The app's own hostnames from `DATABRICKS_HOST` and `DATABRICKS_APP_URL`, for
    `ChromiumConfig.own_hosts`. A render carries no credential, but the app must not be a way
    to probe its own platform's login surface."""
    names = []
    for key in ("DATABRICKS_HOST", "DATABRICKS_APP_URL"):
        value = environ.get(key, "")
        host = urlsplit(value if "//" in value else f"//{value}").hostname
        if host:
            names.append(host)
    return tuple(dict.fromkeys(names))


def check_browser(declared: bool, operator: BrowserOperator | None) -> None:
    """Refuse early, before the app serves."""
    if operator is None:
        if declared:
            raise ValueError(
                "a browser declaration needs the operator's browser binding"
            )
        return
    config = operator.chromium
    if not config.own_hosts:
        raise ValueError("browser binding must name the app's own hosts (own_hosts)")
    wants = [n for n, s in config.sources.items() if s.sandbox.endswith(NOSANDBOX)]
    if wants and not operator.allow_nosandbox:
        raise ValueError("browser source runs without the sandbox: not approved")


def bound_hosts(operator: BrowserOperator | None) -> dict[str, tuple[str, ...]] | None:
    """The hosts the operator approved per source id, for the permission draft."""
    if operator is None:
        return None
    return {name: source.hosts for name, source in operator.chromium.sources.items()}


async def browser_binding(
    operator: BrowserOperator, capture: Observations
) -> BrowserBindingConfig:
    """Build the binding off the event loop (the self-check starts Chromium), with refusal
    alerts and the sandbox-off approval written to the audit log."""
    config = operator.chromium
    tasks: set[asyncio.Task[None]] = set()

    def alert(source: str, count: int) -> None:
        note = capture.capture(
            HOST_ACTOR, f"browser:alert:{source}", "alert", f"refusals={count}", False
        )
        task = asyncio.ensure_future(note)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    throttle = Throttle(config.operator_concurrency, alert=alert)
    built = await asyncio.to_thread(build_browser_binding, config, throttle)
    for name, source in config.sources.items():
        if source.sandbox.endswith(NOSANDBOX):
            await capture.capture(
                HOST_ACTOR,
                f"browser:sandbox-off:{name}",
                "build",
                f"approved by={source.approved_by}",
                False,
            )
    return built
