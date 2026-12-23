"""The platform CLI sends the operator's bearer token: it must not follow redirects."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from batten.hosting.databricks import _platform_cli


def test_rest_over_cli_refuses_redirects_while_sending_the_operator_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/target")
                self.end_headers()
            else:
                seen.append(dict(self.headers))
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # The opener the CLI uses refuses redirects, so a 3xx surfaces as an error and
        # the token never reaches the redirect target.
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/start")
        request.add_header("Authorization", "Bearer FAKE-TOKEN")
        with pytest.raises(urllib.error.HTTPError) as raised:
            _platform_cli._OPENER.open(request, timeout=5)
        assert raised.value.code == 302
        assert seen == []

        # And the CLI opens through that no-redirect opener: a redirect becomes the
        # ordinary workspace-call failure, not a followed one.
        class Refusing:
            def open(self, req: object, timeout: float | None = None) -> None:
                raise urllib.error.HTTPError(str(req), 302, "Found", Message(), None)

        monkeypatch.setattr(_platform_cli, "_OPENER", Refusing())
        monkeypatch.setattr(
            _platform_cli,
            "run_cli",
            lambda argv, cwd: json.dumps({"access_token": "FAKE-TOKEN"}),
        )
        call = _platform_cli.rest_over_cli("https://workspace.example", "dev")
        with pytest.raises(OSError, match="workspace call failed: 302"):
            call("GET", "/api/2.0/foo", None)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
