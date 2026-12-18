"""Who a workspace says a person's own token belongs to, and the groups they are in."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable
from typing import Protocol
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener
from urllib.request import Request as HttpRequest

Verified = tuple[str, str] | tuple[str, str, frozenset[str]]


class TokenVerifier(Protocol):
    """Who a workspace says this token belongs to: `(user id, user name)`, or None. A verifier
    that also reads the person's workspace groups returns `(user id, user name, group ids)`:
    all of the person's groups as the workspace reports them (nested ones, if it reports them),
    or None when they could not be read."""

    def __call__(self, token: str) -> Awaitable[Verified | None]: ...


class _NoRedirect(HTTPRedirectHandler):
    """A redirect would carry the bearer token to another host; refuse it."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_OPENER = build_opener(_NoRedirect)


class WorkspaceMe:
    """Verifies a token by asking the workspace who it belongs to (SCIM `Me`), and reads the
    person's group ids from the same answer. Databricks documents `Me` as listing inherited
    groups too (type `indirect`), so nesting would be the workspace's to resolve; the dev
    workspace showed only `direct` entries, so that is documented, not observed. A `groups`
    value that is not a list of objects with string ids is a failed read, not an empty one.
    This stricter parse and the 64 KiB cap apply to every `token`-mode deployment, and so does
    refusing an answer that says the person is not active.

    The caller sends only the token it was given, to the workspace host the deployment names,
    to the workspace host only (no redirects), with a per-read timeout, a total deadline and a
    response cap. Any failure is `None`: unknown, never "let it through"."""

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
        """The response, read in chunks inside the total deadline, or None."""
        request = HttpRequest(self._url, headers={"Authorization": f"Bearer {token}"})
        stop = time.monotonic() + self._deadline
        body = b""
        try:
            with _OPENER.open(request, timeout=self._timeout) as response:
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
        groups = _group_ids(value.get("groups", []))
        return None if groups is None else (identifier, name, groups)

    async def __call__(self, token: str) -> Verified | None:
        return await asyncio.to_thread(self._fetch, token)

    def __repr__(self) -> str:
        return "WorkspaceMe()"


def _group_ids(listed: object) -> frozenset[str] | None:
    """The ids in a SCIM `groups` list, or None when the list is not well formed."""
    if not isinstance(listed, list) or any(
        not isinstance(g, dict) or not isinstance(g.get("value"), str) for g in listed
    ):
        return None
    return frozenset(g["value"] for g in listed)
