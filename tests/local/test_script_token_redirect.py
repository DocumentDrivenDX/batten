from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import ModuleType

import pytest
import workspace_apps
import workspace_host_run
from probes import browser_probe, identity_probe


@pytest.mark.parametrize(
    ("module", "command", "send"),
    [
        (
            workspace_host_run,
            "databricks",
            lambda url: workspace_host_run.call("dev", url, "/start"),
        ),
        (
            workspace_apps,
            "databricks",
            lambda url: workspace_apps.call("dev", url, "/start"),
        ),
        (browser_probe, "cli", lambda url: browser_probe.fetch(url + "/start")),
        (identity_probe, "cli", lambda url: identity_probe.fetch(url + "/start")),
    ],
)
def test_a_redirect_does_not_carry_the_operator_token(
    module: ModuleType,
    command: str,
    send: Callable[[str], object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, str | None] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen[self.path] = self.headers.get("Authorization")
            body = b"{}"
            self.send_response(302 if self.path == "/start" else 200)
            self.send_header("Location", "/target")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None: ...

    monkeypatch.setattr(
        module,
        command,
        lambda *args, **kwargs: json.dumps({"access_token": "FAKE-TOKEN"}),
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        send(f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert seen == {"/start": "Bearer FAKE-TOKEN", "/target": None}
