"""The join page and route of an App that admits people by invitation (SD-034 2.3 and 5.2).

The page reads the link token from the fragment, drops it from the address bar and posts it
to the route; it loads no script but its own. With no fragment it tells the person to open
the link in their email again."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

from batten.contracts import Actor
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

from .identity import DatabricksPersonIdentities

JOIN_PATH = "/_batten/join"
SCRIPT_PATH = "/_batten/join.js"
MAX_BODY_BYTES = 4096
PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Join</title>
<script src="/_batten/join.js" defer></script>
</head>
<body>
<main><p id="status">Joining…</p></main>
</body>
</html>
"""
SCRIPT = """(function () {
  var status = document.getElementById("status");
  var token = window.location.hash.slice(1);
  window.history.replaceState(null, "", window.location.pathname);
  if (!token) {
    status.textContent =
      "This page needs the link from your invitation. Open the link in your email again.";
    return;
  }
  window
    .fetch("/_batten/join", {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ token: token, fields: {} }),
    })
    .then(
      function (response) {
        if (response.ok) {
          window.location.replace("/");
        } else {
          status.textContent =
            "This invitation cannot be used. Ask the person who invited you for a new one.";
        }
      },
      function () {
        status.textContent = "Joining failed. Open the link in your email again.";
      },
    );
})();
"""
_STATIC = {"cache-control": "no-store", "x-content-type-options": "nosniff"}


async def _body(request: Request) -> object:
    """The posted JSON, or None when it is too large or not JSON."""
    received = b""
    try:
        async for chunk in request.stream():
            received += chunk
            if len(received) > MAX_BODY_BYTES:
                return None
    except ClientDisconnect:
        return None
    try:
        return json.loads(received)
    except ValueError:
        return None


def _before(
    request: Request, found: Actor | str, hostname: str, origin: str
) -> str | None:
    """Why the request is refused before it reaches the door, if it is."""
    if not isinstance(found, Actor):
        return found
    if request.headers.getlist("x-forwarded-host") != [hostname]:
        return "host"
    if request.method in {"GET", "HEAD"}:
        return None
    if request.method != "POST" or request.url.path != JOIN_PATH:
        return "method"
    return None if request.headers.getlist("origin") == [origin] else "origin"


async def join_response(
    request: Request,
    identities: DatabricksPersonIdentities,
    hostname: str,
    origin: str,
    refuse: Callable[[str], Awaitable[Response]],
) -> Response:
    """The page, its script, or the outcome of joining. A refusal is the gate's uniform 403;
    a refused join was recorded as `identity:admitted` by the door, so only refusals before
    it reach the gate's record."""
    door, found = identities.invited, identities.identify(request)
    reason = _before(request, found, hostname, origin)
    if reason is not None or door is None or not isinstance(found, Actor):
        return await refuse(reason or "unknown")
    if request.method != "POST":
        script = request.url.path == SCRIPT_PATH
        kind = "text/javascript" if script else "text/html"
        return Response(SCRIPT if script else PAGE, media_type=kind, headers=_STATIC)
    body = await _body(request)
    given = body if isinstance(body, dict) else {}
    on_roster = found.subject in identities.people or identities.guests.admitted(found)
    if await door.join(found, given.get("token"), given.get("fields", {}), on_roster):
        return JSONResponse(
            {"status": "denied", "code": "denied"}, status_code=403, headers=_STATIC
        )
    return JSONResponse({"status": "joined"}, headers=_STATIC)
