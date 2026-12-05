"""In-memory directory and outbox for tests and the local host's development use."""

from __future__ import annotations

from collections.abc import Mapping

from batten.notify import Message

__all__ = ["MemoryDirectory", "Outbox"]


class MemoryDirectory:
    """`addresses` maps `(recipient, kind)` to an address."""

    def __init__(self, addresses: Mapping[tuple[str, str], str]) -> None:
        self._addresses = dict(addresses)

    async def address(self, recipient: str, kind: str) -> str | None:
        return self._addresses.get((recipient, kind))


class Outbox:
    """A backend that keeps what it was asked to deliver."""

    def __init__(self, fail: bool = False) -> None:
        self.messages: list[Message] = []
        self.fail = fail

    async def deliver(self, message: Message) -> str:
        if self.fail:
            raise RuntimeError("provider down")
        self.messages.append(message)
        return f"mem-{len(self.messages)}"
