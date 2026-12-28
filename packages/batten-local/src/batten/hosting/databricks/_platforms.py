from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from batten.hosting.sources import IdentitySource
from starlette.requests import Request

from ._apps_headers import (
    AppsHeaders,
    apps_private_header,
    apps_token,
    forwarded_host,
    is_forwarded_header,
)
from ._deployment import PLATFORM_APPS


def host_header(request: Request) -> Sequence[str]:
    return request.headers.getlist("host")


def no_token(_request: Request) -> str | None:
    return None


@dataclass(frozen=True)
class Platform:
    name: str
    host_of: Callable[[Request], Sequence[str]]
    source: Callable[[], IdentitySource]
    token_of: Callable[[Request], str | None] = no_token
    strip: Callable[[bytes], bool] = is_forwarded_header


APPS_PLATFORM = Platform(
    PLATFORM_APPS,
    forwarded_host,
    AppsHeaders,
    apps_token,
    apps_private_header,
)


PLATFORMS = {PLATFORM_APPS: APPS_PLATFORM}
_STARTED: list[Platform] = []


def start_as(platform: Platform) -> None:
    if _STARTED and _STARTED[0] != platform:
        raise ValueError("the host platform is already set for this process")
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
