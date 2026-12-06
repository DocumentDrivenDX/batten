"""The per-job loopback proxy: `CONNECT host:443` only, to approved hosts, to checked addresses."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import secrets
from collections.abc import Awaitable, Callable, Sequence

from batten.browser import Refused, host_ok, split_entry

from ._policy import AddressPolicy, Resolver

Dialer = Callable[
    [str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
]
HEAD_LIMIT = 8192
HEAD_SECONDS = 5.0


async def _open(
    address: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(address, port)


def parse_target(text: str) -> str | None:
    """The host of `host:443`, or None for anything else: userinfo, brackets, uppercase,
    a trailing dot, non-ASCII, another port, or a name `host_ok` refuses."""
    host, colon, port = text.partition(":")
    if not colon or port != "443" or not text.isascii() or "@" in text:
        return None
    return host if host_ok(host) else None


class JobProxy:
    """One job's proxy. It resolves a name once per CONNECT, requires every answer to pass
    the policy, then connects to the checked address literal and relays bytes. Anything it
    does not allow sets `refused` and closes; nothing says why."""

    def __init__(
        self,
        hosts: Sequence[str],
        resolver: Resolver,
        policy: AddressPolicy,
        budget: int,
        dialer: Dialer = _open,
        on_refuse: Callable[[], None] | None = None,
    ) -> None:
        self._hosts = {split_entry(h)[0] for h in hosts}
        self._resolver, self._policy, self._dial = resolver, policy, dialer
        self._budget, self._on_refuse = budget, on_refuse
        self.credential = secrets.token_urlsafe(24)
        self.refused = False
        self.tunnels = 0
        self.port = 0
        self._server: asyncio.Server | None = None
        self._pipes: set[asyncio.StreamWriter] = set()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for writer in list(self._pipes):
            writer.close()
        if self._server is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 1)

    def _refuse(self) -> Refused:
        self.refused = True
        if self._on_refuse is not None:
            self._on_refuse()
        return Refused()

    async def _head(self, reader: asyncio.StreamReader) -> list[str]:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_SECONDS)
        if len(raw) > HEAD_LIMIT:
            raise self._refuse()
        return raw.decode("latin-1").split("\r\n")[:-2]

    def _target(self, lines: list[str]) -> tuple[str, bool]:
        """The approved host and whether the request carried the job credential. A missing
        credential is Chromium's first, unauthenticated attempt; a wrong one is a refusal."""
        parts = lines[0].split(" ") if lines else []
        if (
            len(parts) != 3
            or parts[0] != "CONNECT"
            or not parts[2].startswith("HTTP/1.")
        ):
            raise self._refuse()
        host = parse_target(parts[1])
        if host is None or host not in self._hosts or self.tunnels >= self._budget:
            raise self._refuse()
        given = ""
        for line in lines[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "proxy-authorization":
                given = value.strip()
        if not given:
            return host, False
        token = base64.b64encode(b"job:" + self.credential.encode()).decode()
        if not hmac.compare_digest(given.encode(), ("Basic " + token).encode()):
            raise self._refuse()
        return host, True

    async def _authenticated(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> str:
        host, ok = self._target(await self._head(reader))
        if not ok:
            writer.write(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                b'Proxy-Authenticate: Basic realm="job"\r\n'
                b"Content-Length: 0\r\n\r\n"
            )
            await writer.drain()
            host, ok = self._target(await self._head(reader))
        if not ok:
            raise self._refuse()
        return host

    async def _connect(
        self, host: str
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            answers = await self._resolver.resolve(host)
        except Exception:
            raise self._refuse() from None
        if not self._policy.all_allowed(answers):
            raise self._refuse()
        for address in answers:
            try:
                return await self._dial(address, 443)
            except OSError:
                continue
        raise ConnectionError

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._pipes.add(writer)
        try:
            host = await self._authenticated(reader, writer)
            self.tunnels += 1
            upstream = await self._connect(host)
            self._pipes.add(upstream[1])
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await self._relay(reader, writer, upstream)
        except (Refused, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            self._fail(writer)
        except asyncio.LimitOverrunError:
            self._refuse()
            self._fail(writer)
        finally:
            writer.close()
            self._pipes.discard(writer)

    @staticmethod
    def _fail(writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

    async def _relay(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        upstream: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    ) -> None:
        up_reader, up_writer = upstream

        async def pump(
            source: asyncio.StreamReader, sink: asyncio.StreamWriter
        ) -> None:
            with contextlib.suppress(OSError, asyncio.CancelledError):
                while chunk := await source.read(65536):
                    sink.write(chunk)
                    await sink.drain()
            sink.close()

        try:
            await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))
        finally:
            up_writer.close()
            self._pipes.discard(up_writer)
