"""The hand-off between broker instances (CONTRACT-023). Defines the seam; opens no socket."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ._values import ChannelSpec, Limits, Message


class RelayLost(Exception):
    """The relay could not take a message. The broker absorbs it: viewers on this
    instance still receive the message and the audit outcome is `relay_lost`."""


@dataclass(frozen=True)
class Sent:
    local: int
    relayed: bool


class Relay(Protocol):
    async def send(
        self, spec: ChannelSpec, value: object, to: str | None, *, limit: Limits
    ) -> None: ...

    def attach(self, deliver: Callable[[Message, str | None], None]) -> None: ...

    async def watch(self, active: bool) -> None: ...

    async def aclose(self) -> None: ...
