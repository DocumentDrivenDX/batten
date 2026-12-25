from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from ._values import ServiceBinding


class Store(Protocol):
    async def issue(self, binding: ServiceBinding) -> None: ...

    async def activate(self, requirement: str, binding: str, by: str) -> None: ...

    async def retire(self, requirement: str, by: str) -> None: ...

    async def active(self, requirement: str) -> ServiceBinding | None: ...

    async def history(self, requirement: str) -> Sequence[ServiceBinding]: ...
