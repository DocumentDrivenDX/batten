"""The durable binding store protocol."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from ._values import ServiceBinding


class Store(Protocol):
    """Immutable binding revisions and one active revision per requirement revision."""

    async def issue(self, binding: ServiceBinding) -> None:
        """Record a revision. The same ID with different content is `artifact_invalid`."""
        ...

    async def activate(self, requirement: str, binding: str, by: str) -> None: ...

    async def retire(self, requirement: str, by: str) -> None:
        """Deactivate; revisions stay for audit."""
        ...

    async def active(self, requirement: str) -> ServiceBinding | None: ...

    async def history(self, requirement: str) -> Sequence[ServiceBinding]: ...
