from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from batten.hosting.sources import IdentitySource
from batten.lakebase import serve_as_service_principal
from starlette.requests import Request

from ._apps_headers import (
    TOKEN_HEADER,
    AppsHeaders,
    apps_token,
    forwarded_host,
)
from ._deployment import APPS


@dataclass(frozen=True)
class Platform:
    name: str
    host_of: Callable[[Request], Sequence[str]]
    source: Callable[[], IdentitySource]
    private: frozenset[bytes]
    token_of: Callable[[Request], str | None]


APPS_PLATFORM = Platform(
    APPS,
    forwarded_host,
    AppsHeaders,
    frozenset({TOKEN_HEADER.encode()}),
    apps_token,
)


PLATFORMS = {APPS: APPS_PLATFORM}
_STARTED: list[Platform] = []


def start_as(platform: Platform) -> None:
    if _STARTED and _STARTED[0] != platform:
        raise ValueError("the host platform is already set for this process")
    serve_as_service_principal()
    _STARTED[:] = [platform]


def platform_named(name: str) -> Platform:
    try:
        return PLATFORMS[name]
    except KeyError:
        raise ValueError("unsupported host platform") from None


def process_platform() -> Platform:
    if not _STARTED:
        raise ValueError(
            "no launcher named the host platform: start the application with"
            " python -P -m batten.hosting.databricks.apps"
        )
    return _STARTED[0]
