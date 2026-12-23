"""Standard-library HTTPS transport: port 443, no redirects, bounded body, bounded time.

Three rules hold for every request (CONTRACT-029):

* The host name is resolved once, every answer must pass the address policy, and the socket
  is opened to a checked address. TLS still verifies the certificate against the approved
  host name, so a name that later resolves differently cannot be reached between the check
  and the connect.
* One deadline covers connect, handshake, request, headers and body. A watchdog closes the
  socket when it passes, so a server that drips bytes cannot hold the worker thread.
* A timeout is `egress_limit`; any other transport failure is `egress_failed`, with no
  detail."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import http.client
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping

from batten.network.egress import EgressError, RawResponse
from batten.network.egress.address import (
    PRIVATE_ALLOWED,
    PUBLIC_ONLY,
    AddressPolicy,
    Resolver,
    system_resolver,
)

Connect = Callable[[tuple[str, int], float], socket.socket]
Wrap = Callable[[socket.socket, str], socket.socket]

CHUNK = 8192
PORT = 443


def _connect(address: tuple[str, int], timeout: float) -> socket.socket:
    return socket.create_connection(address, timeout)


def _wrap(sock: socket.socket, host: str) -> socket.socket:
    return ssl.create_default_context().wrap_socket(sock, server_hostname=host)


class _Pinned(http.client.HTTPSConnection):
    """Connects to an already checked address and verifies TLS against the host name."""

    def __init__(
        self,
        host: str,
        addresses: list[str],
        deadline: float,
        connect: Connect,
        wrap: Wrap,
    ) -> None:
        super().__init__(host, PORT)
        self._addresses = addresses
        self._deadline = deadline
        self._dial = connect
        self._wrap = wrap

    def connect(self) -> None:
        failure: OSError | None = None
        for address in self._addresses:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            try:
                raw = self._dial((address, PORT), remaining)
            except OSError as error:
                failure = error
                continue
            try:
                self.sock = self._wrap(raw, self.host)
            except BaseException:
                raw.close()
                raise
            return
        raise failure or OSError


class HttpsTransport:
    """`allow_private_hosts` is the operator's opt-in, for a local host only: private,
    loopback and link-local answers pass, cloud metadata and other special answers do not.
    `resolver`, `connect` and `wrap` exist so tests can script the outside world."""

    def __init__(
        self,
        *,
        allow_private_hosts: bool = False,
        resolver: Resolver = system_resolver,
        policy: AddressPolicy | None = None,
        connect: Connect = _connect,
        wrap: Wrap = _wrap,
        max_concurrent: int = 8,
        public_concurrent: int = 4,
    ) -> None:
        self._policy = policy or (
            PRIVATE_ALLOWED if allow_private_hosts else PUBLIC_ONLY
        )
        self._resolver = resolver
        self._connect = connect
        self._wrap = wrap
        self._public_concurrent = public_concurrent
        self._public: HttpsTransport | None = None
        self._public_lock = threading.Lock()
        # Egress has its own bounded pools, so slow servers cannot starve the default
        # executor that storage and database calls use. Name resolution cannot be
        # interrupted: it runs on a smaller pool and is abandoned at the deadline, so the
        # threads a hostile resolver can hold are capped.
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_concurrent, thread_name_prefix="batten-egress"
        )
        self._lookups = concurrent.futures.ThreadPoolExecutor(
            max(1, max_concurrent // 2), thread_name_prefix="batten-egress-dns"
        )

    @property
    def address_policy(self) -> AddressPolicy:
        """The policy applied to every answer; a host that must keep it on checks this."""
        return self._policy

    def isolated(self) -> HttpsTransport:
        """The transport for the public-fetch connection: the same rules, its own pools, and
        always the public-address policy. Its hosts and name servers are chosen by a URL, so a
        stalled lookup or a slow host holds only these threads, never an approved host's."""
        with self._public_lock:
            if self._public is None:
                self._public = HttpsTransport(
                    resolver=self._resolver,
                    policy=PUBLIC_ONLY,
                    connect=self._connect,
                    wrap=self._wrap,
                    max_concurrent=self._public_concurrent,
                    public_concurrent=self._public_concurrent,
                )
            return self._public

    async def send(
        self,
        *,
        host: str,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_ms: int,
        max_bytes: int,
    ) -> RawResponse:
        failed = "egress_failed"
        try:
            return await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    self._pool,
                    self._send,
                    host,
                    method,
                    target,
                    headers,
                    body,
                    timeout_ms,
                    max_bytes,
                ),
                timeout_ms / 1000 + 1,
            )
        except TimeoutError:
            failed = "egress_limit"
        except EgressError as error:
            failed = error.code
        except Exception:
            failed = "egress_failed"
        except BaseException:
            del headers
            raise
        del headers
        raise EgressError(failed)

    def _send(
        self,
        host: str,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_ms: int,
        max_bytes: int,
    ) -> RawResponse:
        deadline = time.monotonic() + timeout_ms / 1000
        addresses = self._policy.check(self._resolve(host, deadline))
        connection = _Pinned(host, addresses, deadline, self._connect, self._wrap)
        expired = threading.Event()
        watchdog = threading.Timer(
            max(deadline - time.monotonic(), 0), _abort, (connection, expired)
        )
        watchdog.daemon = True
        watchdog.start()
        try:
            result = self._exchange(
                connection, method, target, headers, body, max_bytes, deadline
            )
            if expired.is_set():
                raise TimeoutError
            return result
        except OSError:
            if expired.is_set():
                raise TimeoutError from None
            raise
        except http.client.HTTPException:
            if expired.is_set():
                raise TimeoutError from None
            raise OSError from None
        finally:
            watchdog.cancel()
            connection.close()

    def _resolve(self, host: str, deadline: float) -> list[str]:
        lookup = self._lookups.submit(self._resolver, host, PORT)
        try:
            return list(lookup.result(max(deadline - time.monotonic(), 0)))
        except concurrent.futures.TimeoutError:
            lookup.cancel()
            raise TimeoutError from None

    @staticmethod
    def _exchange(
        connection: _Pinned,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes | None,
        max_bytes: int,
        deadline: float,
    ) -> RawResponse:
        connection.request(method, target, body=body, headers=dict(headers))
        reply = connection.getresponse()
        expected = reply.length
        data = bytearray()
        while len(data) <= max_bytes:
            if time.monotonic() >= deadline:
                raise TimeoutError
            chunk = reply.read(min(CHUNK, max_bytes + 1 - len(data)))
            if not chunk:
                break
            data += chunk
        if expected is not None and len(data) <= max_bytes and len(data) != expected:
            raise OSError  # the server closed before the declared length
        reply_headers = reply.getheaders()
        if (
            300 <= reply.status < 400
            and sum(1 for key, _ in reply_headers if key.lower() == "location") > 1
        ):
            raise EgressError("egress_refused")
        return RawResponse(
            reply.status,
            {key: value for key, value in reply_headers},
            bytes(data[:max_bytes]),
            len(data) > max_bytes,
        )


def _abort(connection: http.client.HTTPSConnection, expired: threading.Event) -> None:
    expired.set()
    sock = connection.sock
    if sock is None:
        return
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()


__all__ = ["HttpsTransport"]
