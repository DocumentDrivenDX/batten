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
    chromium: ChromiumConfig
    allow_nosandbox: bool = False


def own_hosts(environ: Mapping[str, str]) -> tuple[str, ...]:
    names = []
    for key in ("DATABRICKS_HOST", "DATABRICKS_APP_URL"):
        value = environ.get(key, "")
        host = urlsplit(value if "//" in value else f"//{value}").hostname
        if host:
            names.append(host)
    return tuple(dict.fromkeys(names))


def check_browser(declared: bool, operator: BrowserOperator | None) -> None:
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
    if operator is None:
        return None
    return {name: source.hosts for name, source in operator.chromium.sources.items()}


async def browser_binding(
    operator: BrowserOperator, capture: Observations
) -> BrowserBindingConfig:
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
