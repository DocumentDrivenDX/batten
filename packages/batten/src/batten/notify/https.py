"""A generic HTTPS JSON delivery backend for an email API or a chat service.

The operator writes the request as a JSON skeleton; each string leaf may use `$to`, `$subject`,
`$body` and `$sender`, filled with `string.Template` one leaf at a time, so a value cannot add
keys or change the structure. The host, the path and every key are the operator's. The backend
takes the egress `Transport` (port 443, no redirect) and an async `key()` that the host backs
with `batten.secrets`; the application never sees the credential.
"""

from __future__ import annotations

import html
import json
import re
import string
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, cast

from batten.network.egress import EgressError, Transport
from batten.notify import Message, NotifyError, valid_address

__all__ = ["HttpsBackend", "HttpsBackendConfig"]

HOST = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
TARGET = re.compile(r"^/(?!/)[A-Za-z0-9._~!&'()*+,;=:@%/?-]*$")
HEADER = re.compile(r"^[A-Za-z0-9-]{1,64}$")
NAMES = ("to", "subject", "body", "sender")
MAX_REQUEST_BYTES = 262_144
MAX_RESPONSE_BYTES = 65_536
FORBIDDEN = frozenset({"content-type", "content-length", "host", "transfer-encoding"})


@dataclass(frozen=True, repr=False)
class HttpsBackendConfig:
    host: str  # FQDN, port 443 only, no IP literal
    target: str  # path and query, begins with "/", never substituted
    request: Mapping[str, object]  # JSON skeleton; string leaves may use $to etc.
    sender: str  # operator-owned From value, substituted as $sender
    credential_header: str | None = "Authorization"
    credential_scheme: str | None = (
        "Bearer"  # None: the header value is the secret alone
    )
    idempotency_header: str | None = None
    success_json: tuple[str, object] | None = None  # e.g. ("ok", True)
    id_path: str | None = None  # dotted path to the provider message id
    refused_statuses: frozenset[int] = field(default_factory=frozenset)
    timeout_ms: int = 10_000  # 1 to 30,000
    # How the service renders text: `html` escapes `& < > " '` in subject and body; `chat`
    # escapes `& < >` (Slack-style markup such as <!channel>); `plain` sends text as it is.
    format: Literal["plain", "html", "chat"] = "plain"

    def __repr__(self) -> str:
        return f"HttpsBackendConfig(host={self.host!r})"

    def __post_init__(self) -> None:
        bad = (
            HOST.fullmatch(self.host) is None
            or TARGET.fullmatch(self.target) is None
            or "$" in self.target
            or not self.sender
            or type(self.timeout_ms) is not int
            or not 1 <= self.timeout_ms <= 30_000
            or any(
                not _header_ok(h)
                for h in (self.credential_header, self.idempotency_header)
            )
            or any(type(s) is not int for s in self.refused_statuses)
            or self.format not in ("plain", "html", "chat")
        )
        if bad:
            raise ValueError("invalid https notify backend settings")
        _fill(
            self.request, dict.fromkeys(NAMES, "")
        )  # fails on an unknown name or bad leaf


def _header_ok(name: str | None) -> bool:
    return name is None or (
        HEADER.fullmatch(name) is not None and name.lower() not in FORBIDDEN
    )


def _fill(node: object, names: Mapping[str, str]) -> object:
    """Substitute per string leaf; keys, numbers and booleans are copied as they are."""
    if isinstance(node, str):
        try:
            return string.Template(node).substitute(names)
        except (KeyError, ValueError):
            raise ValueError("invalid https notify request template") from None
    if isinstance(node, Mapping):
        items = cast("Mapping[object, object]", node).items()
        if not all(isinstance(k, str) for k, _ in items):
            raise ValueError("invalid https notify request template")
        return {k: _fill(v, names) for k, v in items}
    if isinstance(node, (list, tuple)):
        return [_fill(v, names) for v in cast("list[object]", node)]
    if node is None or isinstance(node, (bool, int, float)):
        return node
    raise ValueError("invalid https notify request template")


def _dig(data: object, path: str) -> object:
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = cast("dict[str, object]", data)[part]
    return data


class HttpsBackend:
    def __init__(
        self,
        transport: Transport,
        key: Callable[[], Awaitable[str]] | None,
        config: HttpsBackendConfig,
    ) -> None:
        if (key is None) != (config.credential_header is None):
            raise ValueError("a credential header and a key come together")
        self._transport, self._key, self._config = transport, key, config

    def __repr__(self) -> str:
        return f"HttpsBackend(host={self._config.host!r})"

    async def _headers(self, message: Message) -> dict[str, str]:
        config = self._config
        headers = {"Content-Type": "application/json"}
        if config.idempotency_header is not None and message.idempotency:
            headers[config.idempotency_header] = message.idempotency
        if self._key is not None and config.credential_header is not None:
            try:
                secret = await self._key()
            except Exception:
                raise NotifyError("unavailable", message.channel) from None
            scheme = config.credential_scheme
            headers[config.credential_header] = (
                f"{scheme} {secret}" if scheme else secret
            )
        return headers

    def _escape(self, text: str) -> str:
        if self._config.format == "html":
            return html.escape(text)
        if self._config.format == "chat":
            return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return text

    def _body(self, message: Message) -> bytes:
        names = {
            "to": message.address,
            "subject": self._escape(message.subject),
            "body": self._escape(message.body),
            "sender": self._config.sender,
        }
        body = json.dumps(_fill(self._config.request, names)).encode()
        if len(body) > MAX_REQUEST_BYTES:
            raise NotifyError("invalid_request", "values")
        return body

    async def deliver(self, message: Message) -> str:
        config = self._config
        if message.kind == "email" and not valid_address(message.address):
            raise NotifyError("recipient_refused", message.channel)
        body = self._body(message)
        headers = await self._headers(message)
        try:
            raw = await self._transport.send(
                host=config.host,
                method="POST",
                target=config.target,
                headers=headers,
                body=body,
                timeout_ms=config.timeout_ms,
                max_bytes=MAX_RESPONSE_BYTES,
            )
        except EgressError:
            raise NotifyError("unavailable", message.channel) from None
        return self._receipt(message, raw.status, raw.body, raw.truncated)

    def _receipt(
        self, message: Message, status: int, body: bytes, truncated: bool
    ) -> str:
        config, channel = self._config, message.channel
        if status == 429:
            raise NotifyError("backpressure", channel)
        if status in config.refused_statuses:
            raise NotifyError("recipient_refused", channel)
        if truncated or not 200 <= status < 300:
            raise NotifyError("unavailable", channel)
        found: object = None
        if config.success_json is not None or config.id_path is not None:
            try:
                data = json.loads(body)
            except ValueError:
                raise NotifyError("unavailable", channel) from None
            if config.success_json is not None:
                name, expected = config.success_json
                if _dig(data, name) != expected:
                    raise NotifyError("unavailable", channel)
            found = _dig(data, config.id_path) if config.id_path else None
        if isinstance(found, (str, int)) and not isinstance(found, bool):
            return str(found)[:128]
        return "https-" + (message.idempotency[:16] or "accepted")
