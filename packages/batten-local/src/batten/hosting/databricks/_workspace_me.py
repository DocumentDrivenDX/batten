from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Mapping
from typing import Protocol
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, OpenerDirector, build_opener
from urllib.request import Request as HttpRequest

from ._group_names import displays

Verified = tuple[str, str] | tuple[str, str, frozenset[str] | Mapping[str, str]]


class TokenVerifier(Protocol):
    def __call__(self, token: str) -> Awaitable[Verified | None]: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_OPENER: OpenerDirector | None = None


class WorkspaceMe:
    path = "/api/2.0/preview/scim/v2/Me"

    def __init__(
        self,
        host: str,
        timeout: float = 3.0,
        limit: int = 65536,
        deadline: float = 5.0,
        scheme: str = "https",
        *,
        require_active: bool = False,
    ) -> None:
        self._url = f"{scheme}://{host}{self.path}"
        self._timeout, self._limit, self._deadline = timeout, limit, deadline
        self._require_active = require_active

    def _body(self, token: str) -> bytes | None:
        request = HttpRequest(self._url, headers={"Authorization": f"Bearer {token}"})
        stop = time.monotonic() + self._deadline
        body = b""
        try:
            with (_OPENER or build_opener(_NoRedirect)).open(
                request, timeout=self._timeout
            ) as response:
                while len(body) <= self._limit and time.monotonic() < stop:
                    chunk = response.read1(4096)
                    if not chunk:
                        return body
                    body += chunk
        except (OSError, ValueError, HTTPError):
            return None
        return None

    def _fetch(self, token: str) -> Verified | None:
        body = self._body(token)
        if body is None or len(body) > self._limit:
            return None
        try:
            value = json.loads(body)
        except ValueError:
            return None
        if (
            not isinstance(value, dict)
            or value.get("active") is False
            or (self._require_active and value.get("active") is not True)
        ):
            return None
        identifier, name = value.get("id"), value.get("userName")
        if not isinstance(identifier, str) or not isinstance(name, str):
            return None
        groups = displays(value.get("groups", []))
        return None if groups is None else (identifier, name, groups)

    async def __call__(self, token: str) -> Verified | None:
        return await asyncio.to_thread(self._fetch, token)

    def __repr__(self) -> str:
        return "WorkspaceMe()"
