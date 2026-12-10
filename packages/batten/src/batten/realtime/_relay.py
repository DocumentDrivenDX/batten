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
    """What `Broker.send` did: viewers reached on this instance, and whether the relay took it."""

    local: int
    relayed: bool


class Relay(Protocol):
    """Hand-off between broker instances. Delivery stays at most once."""

    async def send(
        self, spec: ChannelSpec, value: object, to: str | None, *, limit: Limits
    ) -> None:
        """Pass a message to the other instances.

        Raises `RealtimeError("backpressure")` when a ceiling shared by every instance is
        exceeded; any other failure raises `RelayLost`."""
        ...

    def attach(self, deliver: Callable[[Message, str | None], None]) -> None:
        """Called once by the broker: `deliver` hands a message from another instance to
        this instance's viewers."""
        ...

    async def watch(self, active: bool) -> None:
        """True while this instance has a viewer, False when it has none."""
        ...

    async def aclose(self) -> None: ...
