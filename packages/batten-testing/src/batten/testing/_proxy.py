"""The Apps proxy of the fake workspace: it wraps an ASGI app and, for a request that
carries a bearer token the workspace issued, forwards the person as the real proxy does
(`x-forwarded-email`, `-user`, `-host`, `-access-token`), with `Authorization` removed and
any forwarded header from the caller overwritten. That is by construction; no test of it
shows what the real proxy does."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any, Literal

from ._workspace import FakeWorkspace

ASGIApp = Callable[..., Awaitable[None]]
Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

FORWARDED = (
    b"x-forwarded-email",
    b"x-forwarded-user",
    b"x-forwarded-host",
    b"x-forwarded-access-token",
)


class AppsProxy:
    """Set `refusing` to answer every request as one without a valid token."""

    def __init__(
        self,
        app: ASGIApp,
        workspace: FakeWorkspace,
        *,
        unsigned: Literal["401", "redirect", "307"] = "401",
    ) -> None:
        self._app, self._workspace, self._unsigned = app, workspace, unsigned
        self.refusing = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        value = headers.get(b"authorization", b"").decode()
        token = value.removeprefix("Bearer ") if value.startswith("Bearer ") else ""
        person = (
            None if self.refusing or not token else self._workspace._state.who(token)
        )
        if person is None:
            await self._refuse(scope, send)
            return
        kept = [
            (k, v)
            for k, v in scope["headers"]
            if k != b"authorization" and k not in FORWARDED
        ]
        host = headers.get(b"host", b"")
        added = [
            (b"x-forwarded-email", person.user.encode()),
            (b"x-forwarded-user", person.id.encode()),
            (b"x-forwarded-host", host),
            (b"x-forwarded-access-token", token.encode()),
        ]
        await self._app({**scope, "headers": [*kept, *added]}, receive, send)

    async def _refuse(self, scope: Scope, send: Send) -> None:
        status, headers, body = {
            "redirect": (302, [(b"location", b"/login")], b""),
            "307": (307, [(b"location", scope["path"].encode())], b""),
            "401": (
                401,
                [(b"content-type", b"application/json")],
                json.dumps({"error": "sign in"}).encode(),
            ),
        }[self._unsigned]
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        })
        await send({"type": "http.response.body", "body": body})
