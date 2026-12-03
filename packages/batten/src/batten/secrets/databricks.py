"""Databricks secret-scope source. The client is supplied; this module imports none."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable

KEY = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
SCOPE = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")


class DatabricksScopeSource:
    """Reads `key` in one scope through `get(scope, key)`, such as `dbutils.secrets.get`.

    `get` may block; it runs in a worker thread. It returns None for a missing key and
    may raise for any other failure, which the resolver reports as the purpose only.
    """

    def __init__(self, scope: str, get: Callable[[str, str], str | None]) -> None:
        if SCOPE.fullmatch(scope) is None:
            raise ValueError("invalid secret scope name")
        self._scope, self._get = scope, get

    async def read(self, key: str) -> str | None:
        if KEY.fullmatch(key) is None:
            return None
        return await asyncio.to_thread(self._get, self._scope, key)


__all__ = ["DatabricksScopeSource"]
