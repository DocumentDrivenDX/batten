"""Stub identity shim: maps a platform JWT to an invited person and proxies to the host."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

import httpx2 as httpx
import probe
import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import (
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Route

SUBJECTS = {
    "ana@example.org": "1@456",
    "ben@example.org": "2@456",
    "cam@example.org": "3@456",
}
HOST = "http://127.0.0.1:8081"
HOP = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "host",
    "content-length",
}
IDENTITY = {"x-forwarded-email", "x-forwarded-user", "x-forwarded-host"}
INVITES: dict[str, str] = json.loads(os.environ.get("PROOF_INVITES", "{}"))
JWT_HEADERS = os.environ.get(
    "PROOF_JWT_HEADERS", "cf-access-jwt-assertion,x-goog-iap-jwt-assertion"
).split(",")
HOSTNAME = (
    urlsplit(os.environ.get("BATTEN_APP_ORIGIN", "https://localhost")).hostname or ""
)
CLIENT = httpx.AsyncClient(base_url=HOST, timeout=httpx.Timeout(None, connect=5.0))


def email_of(request: Request) -> str | None:
    for name in JWT_HEADERS:
        token = request.headers.get(name)
        if not token:
            continue
        try:
            payload = token.split(".")[1]
            claims = json.loads(
                base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
            )
        except (IndexError, ValueError):
            return None
        email = claims.get("email")
        if isinstance(email, str):
            return email.removeprefix("accounts.google.com:").lower()
    return None


def person_of(request: Request) -> str | None:
    email = email_of(request)
    person = INVITES.get(email) if email else None
    return person if person in SUBJECTS else None


async def healthz(request: Request) -> Response:
    return PlainTextResponse("ok")


async def whoami(request: Request) -> Response:
    person = person_of(request)
    if person is None:
        return JSONResponse(
            {"email": email_of(request), "person": None}, status_code=403
        )
    return JSONResponse({"email": email_of(request), "person": person})


async def sse(request: Request) -> Response:
    seconds = min(int(request.query_params.get("seconds", "330")), 3600)

    async def events() -> AsyncIterator[str]:
        yield "retry: 5000\n\n"
        for tick in range(1, seconds // 5 + 1):
            await asyncio.sleep(5)
            yield f"event: tick\ndata: {tick * 5}\n\n"
        yield "event: done\ndata: end\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


async def probe_route(request: Request) -> Response:
    return JSONResponse(await asyncio.to_thread(probe.report))


async def proxy(request: Request) -> Response:
    person = person_of(request)
    if person is None:
        return JSONResponse({"error": "not invited"}, status_code=403)
    headers = [
        (k, v)
        for k, v in request.headers.items()
        if k not in HOP and k not in IDENTITY and k not in JWT_HEADERS
    ]
    headers += [
        ("x-forwarded-email", person),
        ("x-forwarded-user", SUBJECTS[person]),
        ("x-forwarded-host", HOSTNAME),
    ]
    upstream = await CLIENT.send(
        CLIENT.build_request(
            request.method,
            request.url.path + (f"?{request.url.query}" if request.url.query else ""),
            headers=headers,
            content=request.stream(),
        ),
        stream=True,
    )
    out = [(k, v) for k, v in upstream.headers.items() if k.lower() not in HOP]
    return StreamingResponse(
        upstream.aiter_raw(),
        status_code=upstream.status_code,
        headers=dict(out),
        background=BackgroundTask(upstream.aclose),
    )


app = Starlette(
    routes=[
        Route("/_proof/healthz", healthz),
        Route("/_proof/whoami", whoami),
        Route("/_proof/sse", sse),
        Route("/_proof/probe", probe_route),
        Route(
            "/{path:path}",
            proxy,
            methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
        ),
    ]
)

if __name__ == "__main__":
    uvicorn.run(
        app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False
    )
