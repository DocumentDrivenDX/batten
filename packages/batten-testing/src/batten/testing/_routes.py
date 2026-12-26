from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._state import Me, State

Reply = tuple[int, dict[str, Any]]


@dataclass(frozen=True)
class Request:
    state: State
    url: str
    method: str
    path: str
    authorization: str
    body: bytes
    who: Me | None


@dataclass(frozen=True)
class Route:
    """One REST path. `covers` names the recorded answer or documentation page whose shape
    the route copies. A route with `bearer` set answers only a known, unexpired token."""

    method: str
    path: str
    handler: Callable[[Request], Reply]
    covers: str
    bearer: bool = True


def bearer(authorization: str) -> str:
    scheme, _, token = authorization.partition(" ")
    return token if scheme == "Bearer" else ""
