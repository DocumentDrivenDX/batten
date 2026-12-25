from __future__ import annotations

import html
import json

from starlette.requests import ClientDisconnect, Request

JOIN_PATH = "/_batten/join"
SCRIPT_PATH = "/_batten/join.js"
MAX_BODY_BYTES = 4096
_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Join</title>
<script src="{script}" defer></script>
</head>
<body>
<main><p id="status">Joining…</p></main>
</body>
</html>
"""
_SCRIPT = """(function () {
  var status = document.getElementById("status");
  var token = window.location.hash.slice(1);
  window.history.replaceState(null, "", window.location.pathname);
  if (!token) {
    status.textContent =
      "This page needs the link from your invitation. Open the link in your email again.";
    return;
  }
  window
    .fetch({join}, {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ token: token, fields: {} }),
    })
    .then(
      function (response) {
        if (response.ok) {
          window.location.replace({home});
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


def page(script: str) -> str:
    return _PAGE.replace("{script}", html.escape(script))


def script(join: str, home: str) -> str:
    return _SCRIPT.replace("{join}", json.dumps(join)).replace(
        "{home}", json.dumps(home)
    )


PAGE = page(SCRIPT_PATH)
SCRIPT = script(JOIN_PATH, "/")
STATIC = {"cache-control": "no-store", "x-content-type-options": "nosniff"}


async def read_body(request: Request) -> object:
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
