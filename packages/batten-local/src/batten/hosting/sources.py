from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from starlette.requests import Request
from starlette.routing import BaseRoute


@dataclass(frozen=True)
class SignedIn:
    issuer: str
    subject: str
    session: str
    expires: datetime | None = None
    email: str | None = None


class IdentitySource(Protocol):
    sign_in: str | None

    async def identify(self, request: Request) -> SignedIn | str: ...

    async def still_signed_in(self, session: str) -> bool: ...

    def routes(self) -> Sequence[BaseRoute]: ...

    def ready(self) -> bool: ...


__all__ = ["IdentitySource", "SignedIn"]
