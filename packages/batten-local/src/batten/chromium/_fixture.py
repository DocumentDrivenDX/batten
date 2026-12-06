"""The fake outside world for qualification: a loopback HTTPS fixture, a fake resolver and
tripwires that must see zero connections."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import shutil
import ssl
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PUBLIC = "93.184.216.34"
FIXTURE_HOST = "fixture.example.com"
REBIND_HOST = "rebind.example.com"
Response = tuple[int, dict[str, str], bytes]
Handler = Callable[["Fixture", str, str], Awaitable[Response]]


class FakeResolver:
    """Answers from a table, records every call, and can change its answer per call."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.table: dict[str, list[list[str]]] = {
            FIXTURE_HOST: [[PUBLIC]],
            REBIND_HOST: [[PUBLIC], ["127.0.0.1"]],
        }

    async def resolve(self, host: str) -> list[str]:
        self.calls.append(host)
        answers = self.table.get(host)
        if not answers:
            raise OSError("no such name")
        position = sum(1 for c in self.calls if c == host) - 1
        return list(answers[min(position, len(answers) - 1)])


class Tripwire(asyncio.DatagramProtocol):
    """A TCP listener and a UDP socket on loopback. Any contact is a failure."""

    def __init__(self) -> None:
        self.tcp = 0
        self.udp = 0
        self.tcp_port = 0
        self.udp_port = 0
        self._tcp: asyncio.Server | None = None
        self._udp: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        self._tcp = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.tcp_port = self._tcp.sockets[0].getsockname()[1]
        loop = asyncio.get_running_loop()
        self._udp, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=("127.0.0.1", 0)
        )
        self.udp_port = self._udp.get_extra_info("sockname")[1]

    async def _accept(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.tcp += 1
        writer.close()

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.udp += 1

    @property
    def hits(self) -> int:
        return self.tcp + self.udp

    async def stop(self) -> None:
        if self._tcp is not None:
            self._tcp.close()
        if self._udp is not None:
            self._udp.close()


def make_certificate(directory: Path) -> tuple[Path, Path, str]:
    """A per-run self-signed certificate (the `openssl` command), its key, and its SPKI hash."""
    config = directory / "openssl.cnf"
    config.write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n"
        "[dn]\nCN=fixture\n[ext]\nsubjectAltName=DNS:%s,DNS:%s\n"
        % (FIXTURE_HOST, REBIND_HOST)
    )
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-config",
            str(config),
        ],
        check=True,
        capture_output=True,
    )
    pub = subprocess.run(
        ["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"],
        check=True,
        capture_output=True,
    ).stdout
    der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "der"],
        input=pub,
        check=True,
        capture_output=True,
    ).stdout
    return cert, key, base64.b64encode(hashlib.sha256(der).digest()).decode()


@dataclass
class Fixture:
    """Serves the case pages over TLS on loopback; `dialer` maps the public-looking answer to it."""

    pages: Handler
    resolver: FakeResolver = field(default_factory=FakeResolver)
    tripwire: Tripwire = field(default_factory=Tripwire)
    requests: list[str] = field(default_factory=list)
    reports: list[str] = field(default_factory=list)
    port: int = 0
    spki: str = ""

    async def start(self) -> None:
        self._dir = Path(tempfile.mkdtemp(prefix="batten-fixture-"))
        cert, key, self.spki = make_certificate(self._dir)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        await self.tripwire.start()
        self._server = await asyncio.start_server(
            self._serve, "127.0.0.1", 0, ssl=context
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self._server.close()
        await self.tripwire.stop()
        shutil.rmtree(self._dir, ignore_errors=True)

    async def dialer(
        self, address: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Where a checked address leads: the fixture, whatever its number."""
        return await asyncio.open_connection("127.0.0.1", self.port)

    def reset(self) -> None:
        self.resolver.calls.clear()
        self.requests.clear()
        self.reports.clear()
        self.tripwire.tcp = self.tripwire.udp = 0

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
            method, target, _ = head[0].split(" ")
            host = next(
                (
                    h.partition(":")[2].strip()
                    for h in head[1:]
                    if h.lower().startswith("host:")
                ),
                "",
            )
            self.requests.append(f"{method} {host} {target}")
            parts = urlsplit(target)
            if parts.path == "/public/report":
                self.reports.append(" ".join(parse_qs(parts.query).get("x", [])))
            status, headers, body = await self.pages(self, method, target)
            writer.write(self._wire(status, headers, body))
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError, ValueError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    @staticmethod
    def _wire(status: int, headers: dict[str, str], body: bytes) -> bytes:
        lines = [
            f"HTTP/1.1 {status} X",
            f"Content-Length: {len(body)}",
            "Connection: close",
        ]
        lines += [f"{k}: {v}" for k, v in headers.items()]
        return ("\r\n".join(lines) + "\r\n\r\n").encode() + body
