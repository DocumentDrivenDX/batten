"""A fake of the outside world for the egress transport: scripted DNS and fake sockets.

Nothing here opens a real socket. Addresses are fabricated public-looking ones
(`93.184.216.34`, `8.8.8.8`) and private or special ones; no network is touched."""

from __future__ import annotations

import io
import socket
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

PUBLIC = "93.184.216.34"
OTHER_PUBLIC = "8.8.8.8"


class Resolver:
    """Answers a name with the next scripted answer; the last one repeats."""

    def __init__(self, *answers: Sequence[str]) -> None:
        self._answers = [list(a) for a in answers]
        self.calls: list[tuple[str, int]] = []

    def __call__(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        index = min(len(self.calls), len(self._answers)) - 1
        return self._answers[index]


class _Raw(io.RawIOBase):
    def __init__(self, sock: FakeSocket, data: bytes, drip: float) -> None:
        self._sock, self._data, self._drip, self._at = sock, data, drip, 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: WriteableBuffer) -> int:
        view = memoryview(buffer)
        if self._sock.closed:
            raise OSError("closed")
        if self._drip:
            time.sleep(self._drip)
            if self._sock.closed:
                raise OSError("closed")
        size = 1 if self._drip else len(view)
        chunk = self._data[self._at : self._at + size]
        self._at += len(chunk)
        view[: len(chunk)] = chunk
        return len(chunk)


class FakeSocket:
    def __init__(self, data: bytes, drip: float) -> None:
        self.sent = bytearray()
        self.closed = False
        self._data, self._drip = data, drip

    def settimeout(self, timeout: float | None) -> None:
        return None

    def sendall(self, data: bytes) -> None:
        if self.closed:
            raise OSError("closed")
        self.sent += data

    def makefile(
        self, mode: str = "rb", buffering: int | None = None
    ) -> io.BufferedReader:
        return io.BufferedReader(_Raw(self, self._data, self._drip))

    def shutdown(self, how: int) -> None:
        self.closed = True

    def close(self) -> None:
        self.closed = True


def reply(
    status: int = 200,
    body: bytes = b"ok",
    headers: dict[str, str] | None = None,
    length: int | None = None,
) -> bytes:
    lines = [
        f"HTTP/1.1 {status} X",
        f"Content-Length: {len(body) if length is None else length}",
    ]
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


class Net:
    """The socket factory and TLS wrapper handed to `HttpsTransport`."""

    def __init__(
        self, data: bytes | None = None, drip: float = 0.0, refuse: bool = False
    ) -> None:
        self.data = reply() if data is None else data
        self.drip = drip
        self.refuse = refuse
        self.connects: list[tuple[tuple[str, int], float]] = []
        self.wraps: list[str] = []
        self.sockets: list[FakeSocket] = []

    def connect(self, address: tuple[str, int], timeout: float) -> socket.socket:
        self.connects.append((address, timeout))
        if self.refuse:
            raise OSError("/private/detail")
        fake = FakeSocket(self.data, self.drip)
        self.sockets.append(fake)
        return cast("socket.socket", fake)

    def wrap(self, sock: socket.socket, host: str) -> socket.socket:
        self.wraps.append(host)
        return sock
