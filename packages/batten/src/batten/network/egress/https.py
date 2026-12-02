"""Standard-library HTTPS transport: port 443, no redirects, bounded body."""

from __future__ import annotations

import asyncio
import http.client
from collections.abc import Callable, Mapping

from batten.network.egress import EgressError, RawResponse

Factory = Callable[..., http.client.HTTPSConnection]


class HttpsTransport:
    def __init__(self, factory: Factory = http.client.HTTPSConnection) -> None:
        self._factory = factory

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
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(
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
        except (TimeoutError, OSError):
            raise EgressError("egress_failed") from None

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
        connection = self._factory(host, 443, timeout=timeout_ms / 1000)
        try:
            connection.request(method, target, body=body, headers=dict(headers))
            reply = connection.getresponse()
            data = reply.read(max_bytes + 1)
            return RawResponse(
                reply.status,
                {key: value for key, value in reply.getheaders()},
                data[:max_bytes],
                len(data) > max_bytes,
            )
        finally:
            connection.close()


__all__ = ["HttpsTransport"]
