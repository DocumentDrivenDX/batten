"""A cached Lakebase database credential, minted through the workspace SDK."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable

LOG = logging.getLogger("batten.lakebase")


class LakebaseError(Exception):
    """A credential could not be minted. Carries a code only: SDK text can hold a token or
    a host name, so it is dropped."""

    def __init__(self, code: str = "credential_unavailable") -> None:
        super().__init__(code)
        self.code = code


def workspace_generate(endpoint: str) -> str:
    """Mint through the workspace SDK, imported here so the module needs no SDK. The
    tutorial's `generate_database_credential` takes the endpoint resource name."""
    from databricks.sdk import WorkspaceClient

    client = WorkspaceClient()
    token: object = client.postgres.generate_database_credential(
        endpoint=endpoint
    ).token
    if not isinstance(token, str) or not token:
        raise LakebaseError
    return token


class LakebaseCredentials:
    """`password_sync` for worker threads and `password` for `ConnectionSource`. One mint
    serves every concurrent caller; the token is re-minted `margin_s` before `ttl_s` (our own
    bound under the documented hour: the response's expiry field is never read)."""

    def __init__(
        self,
        endpoint: str,
        *,
        generate: Callable[[str], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = 2_700,
        margin_s: float = 300,
    ) -> None:
        if not endpoint or ttl_s <= margin_s or margin_s < 0:
            raise ValueError("invalid Lakebase credential settings")
        self._endpoint = endpoint
        self._generate = generate
        self._clock, self._ttl, self._margin = clock, ttl_s, margin_s
        self._lock = threading.Lock()
        self._token: str | None = None
        self._minted = 0.0

    def __repr__(self) -> str:
        return "LakebaseCredentials()"

    __str__ = __repr__

    def password_sync(self) -> str:
        with self._lock:
            if (
                self._token is None
                or self._clock() - self._minted >= self._ttl - self._margin
            ):
                self._token = self._mint()
                self._minted = self._clock()
            return self._token

    async def password(self) -> str:
        return await asyncio.to_thread(self.password_sync)

    def invalidate(self) -> None:
        with self._lock:
            self._token = None

    def _mint(self) -> str:
        try:
            token = (self._generate or workspace_generate)(self._endpoint)
        except Exception:
            LOG.warning("lakebase.credential outcome=failed")
            raise LakebaseError from None
        if not isinstance(token, str) or not token:
            LOG.warning("lakebase.credential outcome=failed")
            raise LakebaseError
        LOG.info("lakebase.credential outcome=ok")
        return token
