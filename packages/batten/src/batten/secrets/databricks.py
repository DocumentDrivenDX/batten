from __future__ import annotations

import asyncio
import re
from collections.abc import Callable

KEY = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
SCOPE = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")


class DatabricksScopeSource:
    def __init__(self, scope: str, get: Callable[[str, str], str | None]) -> None:
        if SCOPE.fullmatch(scope) is None:
            raise ValueError("invalid secret scope name")
        self._scope, self._get = scope, get

    async def read(self, key: str) -> str | None:
        if KEY.fullmatch(key) is None:
            return None
        return await asyncio.to_thread(self._get, self._scope, key)


__all__ = ["DatabricksScopeSource"]
