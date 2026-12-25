from __future__ import annotations

import socket
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import certifi
import pytest
import trustme
from batten.hosting.signin import TransportError, https_transport
from batten.hosting.signin._transport import MAX_ANSWER_BYTES


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "https://localhost/elsewhere")
            self.end_headers()
            return
        body = b"x" * (MAX_ANSWER_BYTES + 1) if self.path == "/big" else b"{}"
        self.send_response(404 if self.path == "/missing" else 200)
        self.send_header("Cache-Control", "max-age=900")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return None


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, str]]:
    authority = trustme.CA()
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    authority.issue_cert("localhost").configure_cert(context)
    bundle = tmp_path / "ca.pem"
    authority.cert_pem.write_to_path(str(bundle))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"https://localhost:{httpd.server_port}", str(bundle)
    httpd.shutdown()
    httpd.server_close()


async def test_a_server_the_bundle_vouches_for_is_read(server: tuple[str, str]) -> None:
    origin, bundle = server
    answer = await https_transport(bundle)(origin + "/ok")
    assert (answer.status, answer.body) == (200, b"{}")
    assert answer.headers["cache-control"] == "max-age=900"


async def test_a_server_the_bundle_does_not_vouch_for_is_refused(
    server: tuple[str, str], tmp_path: Path
) -> None:
    other = tmp_path / "other.pem"
    trustme.CA().cert_pem.write_to_path(str(other))
    with pytest.raises(TransportError):
        await https_transport(str(other))(server[0] + "/ok")


async def test_with_no_bundle_the_roots_are_the_locked_certifi_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []
    real = ssl.create_default_context

    def record(*args: Any, **kwargs: Any) -> ssl.SSLContext:
        seen.append(kwargs.get("cafile"))
        return real(*args, **kwargs)

    monkeypatch.setattr(ssl, "create_default_context", record)
    https_transport()
    assert seen == [certifi.where()]


async def test_the_certifi_roots_do_not_vouch_for_a_private_authority(
    server: tuple[str, str],
) -> None:
    with pytest.raises(TransportError):
        await https_transport()(server[0] + "/ok")


async def test_an_answer_over_the_limit_is_refused(server: tuple[str, str]) -> None:
    origin, bundle = server
    with pytest.raises(TransportError):
        await https_transport(bundle)(origin + "/big")


async def test_a_redirect_is_not_followed(server: tuple[str, str]) -> None:
    origin, bundle = server
    answer = await https_transport(bundle)(origin + "/redirect")
    assert answer.status == 302


async def test_an_error_status_is_an_answer(server: tuple[str, str]) -> None:
    origin, bundle = server
    assert (await https_transport(bundle)(origin + "/missing")).status == 404


@pytest.mark.parametrize("url", ["http://localhost/", "file:///etc/hosts", "ftp://x/"])
async def test_only_https_is_spoken(url: str) -> None:
    with pytest.raises(TransportError):
        await https_transport()(url)


@pytest.fixture
def proxy() -> Iterator[tuple[int, list[bytes]]]:
    seen: list[bytes] = []
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)

    def accept() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                seen.append(connection.recv(4096))

    threading.Thread(target=accept, daemon=True).start()
    yield listener.getsockname()[1], seen
    listener.close()


async def test_the_proxy_from_the_environment_is_used(
    server: tuple[str, str],
    proxy: tuple[int, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin, bundle = server
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy[0]}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with pytest.raises(TransportError):
        await https_transport(bundle)(origin + "/ok")
    assert proxy[1][0].startswith(b"CONNECT localhost:")


async def test_no_proxy_from_the_environment_is_honoured(
    server: tuple[str, str],
    proxy: tuple[int, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin, bundle = server
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy[0]}")
    monkeypatch.setenv("NO_PROXY", "localhost")
    answer = await https_transport(bundle)(origin + "/ok")
    assert answer.status == 200
    assert proxy[1] == []
