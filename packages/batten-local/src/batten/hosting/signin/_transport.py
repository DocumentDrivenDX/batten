from __future__ import annotations

import asyncio
import http.client
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

import certifi

MAX_ANSWER_BYTES = 64 * 1024
TIMEOUT_SECONDS = 10.0
_CHUNK = 4096


class TransportError(Exception):
    pass


@dataclass(frozen=True)
class Answer:
    status: int
    headers: Mapping[str, str]
    body: bytes


class Transport(Protocol):
    async def __call__(self, url: str) -> Answer: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _read(response: http.client.HTTPResponse, deadline: float) -> bytes:
    body = bytearray()
    while chunk := response.read1(_CHUNK):
        body += chunk
        if len(body) > MAX_ANSWER_BYTES or time.monotonic() > deadline:
            raise TransportError("answer too long or too slow")
    return bytes(body)


def https_transport(ca_file: str | None = None) -> Transport:
    context = ssl.create_default_context(cafile=ca_file or certifi.where())
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context), _NoRedirect
    )

    def get(url: str) -> Answer:
        deadline = time.monotonic() + TIMEOUT_SECONDS
        try:
            with opener.open(url, timeout=TIMEOUT_SECONDS) as response:
                return Answer(
                    response.status,
                    {k.lower(): v for k, v in response.headers.items()},
                    _read(response, deadline),
                )
        except urllib.error.HTTPError as error:
            return Answer(error.code, {}, b"")
        except (OSError, http.client.HTTPException) as error:
            raise TransportError(type(error).__name__) from None

    async def call(url: str) -> Answer:
        if not url.startswith("https://"):
            raise TransportError("not https")
        try:
            return await asyncio.wait_for(asyncio.to_thread(get, url), TIMEOUT_SECONDS)
        except TimeoutError:
            raise TransportError("timed out") from None

    return call
