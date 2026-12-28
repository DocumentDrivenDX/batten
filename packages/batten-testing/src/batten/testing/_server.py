from __future__ import annotations

import json
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import trustme

from ._registry import INDEX
from ._routes import Reply, Request, bearer
from ._state import State

LOOPBACK = "127.0.0.1"


class Server:
    """A TLS server on an ephemeral loopback port that answers the workspace's REST paths
    over `State`. It runs on a daemon thread of the calling process."""

    def __init__(self, state: State) -> None:
        authority = trustme.CA()
        self._scratch = tempfile.TemporaryDirectory()
        self.ca_file = Path(self._scratch.name) / "ca.pem"
        authority.cert_pem.write_to_path(str(self.ca_file))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        authority.issue_cert(LOOPBACK, "localhost").configure_cert(context)
        self._httpd = ThreadingHTTPServer((LOOPBACK, 0), _handler(state, self))
        self._httpd.socket = context.wrap_socket(self._httpd.socket, server_side=True)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def host(self) -> str:
        return f"{LOOPBACK}:{self._httpd.server_address[1]}"

    @property
    def url(self) -> str:
        return f"https://{self.host}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join()
        self._scratch.cleanup()


def _handler(state: State, server: Server) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def _answer(self, method: str) -> None:
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length)
            path = self.path.split("?", 1)[0]
            authorization = self.headers.get("authorization", "")
            status, found = answer(state, server.url, method, path, authorization, body)
            raw = json.dumps(found).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            state.record(method, path, status)

        def do_GET(self) -> None:
            self._answer("GET")

        def do_POST(self) -> None:
            self._answer("POST")

    return Handler


def answer(
    state: State, url: str, method: str, path: str, authorization: str, body: bytes
) -> Reply:
    failed = state.faulted(method, path)
    if failed is not None:
        return failed, {"error_code": "INTERNAL_ERROR", "message": "fault set by test"}
    route = INDEX.get((method, path))
    if route is None:
        return 404, {"error_code": "ENDPOINT_NOT_FOUND", "message": f"no route {path}"}
    who = state.who(bearer(authorization))
    if route.bearer and who is None:
        return 401, {"error_code": "UNAUTHENTICATED", "message": "invalid token"}
    return route.handler(Request(state, url, method, path, authorization, body, who))
