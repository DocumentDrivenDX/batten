"""Providers over HTTPS: the Anthropic Messages API and OpenAI-compatible chat endpoints.

Both take a `Transport` (the egress transport, which opens port 443 and follows no
redirect) and an async `key()` that the host backs with `batten.secrets`; the application
never sees the key.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping

from batten.contracts import outgoing_traceparent
from batten.model import Message, ModelError, Reply, Request
from batten.network.egress import EgressError, Transport

__all__ = ["AnthropicBackend", "ChatCompletionsBackend"]
MAX_REPLY_BYTES = 1_048_576
JSON_ONLY = "Reply with only a JSON value that matches this JSON Schema: "


def _system(request: Request) -> str:
    parts = [m.content for m in request.messages if m.role == "system"]
    if request.schema is not None:
        parts.append(JSON_ONLY + json.dumps(request.schema))
    return "\n\n".join(parts)


def _turns(messages: tuple[Message, ...]) -> list[dict[str, str]]:
    return [
        {"role": m.role, "content": m.content} for m in messages if m.role != "system"
    ]


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


async def _post(
    transport: Transport,
    host: str,
    target: str,
    headers: Mapping[str, str],
    body: object,
    timeout_ms: int,
) -> Mapping[str, object]:
    trace = outgoing_traceparent()
    traced = {} if trace is None else {"traceparent": trace}
    try:
        raw = await transport.send(
            host=host,
            method="POST",
            target=target,
            headers={"Content-Type": "application/json", **traced, **headers},
            body=json.dumps(body).encode(),
            timeout_ms=timeout_ms,
            max_bytes=MAX_REPLY_BYTES,
        )
    except EgressError:
        raise ModelError("unavailable") from None
    if raw.truncated or not 200 <= raw.status < 300:
        raise ModelError("unavailable")
    try:
        data = json.loads(raw.body)
    except ValueError:
        raise ModelError("unavailable") from None
    if not isinstance(data, dict):
        raise ModelError("unavailable")
    return data


class AnthropicBackend:
    def __init__(
        self,
        transport: Transport,
        key: Callable[[], Awaitable[str]],
        host: str = "api.anthropic.com",
        timeout_ms: int = 60_000,
    ) -> None:
        self._transport, self._key, self._host = transport, key, host
        self._timeout = timeout_ms

    async def complete(self, request: Request) -> Reply:
        body: dict[str, object] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "messages": _turns(request.messages),
        }
        system = _system(request)
        if system:
            body["system"] = system
        headers = {"x-api-key": await self._key(), "anthropic-version": "2023-06-01"}
        data = await _post(
            self._transport, self._host, "/v1/messages", headers, body, self._timeout
        )
        blocks = data.get("content")
        text = "".join(
            str(b.get("text", ""))
            for b in (blocks if isinstance(blocks, list) else [])
            if isinstance(b, dict) and b.get("type") == "text"
        )
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return Reply(
            text, _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
        )


class ChatCompletionsBackend:
    """Any endpoint that speaks `/chat/completions`, such as Databricks model serving."""

    def __init__(
        self,
        transport: Transport,
        host: str,
        key: Callable[[], Awaitable[str]],
        path: str = "/serving-endpoints/chat/completions",
        timeout_ms: int = 60_000,
    ) -> None:
        self._transport, self._host, self._key = transport, host, key
        self._path, self._timeout = path, timeout_ms

    async def complete(self, request: Request) -> Reply:
        system = _system(request)
        turns = ([{"role": "system", "content": system}] if system else []) + _turns(
            request.messages
        )
        body = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "messages": turns,
        }
        headers = {"Authorization": "Bearer " + await self._key()}
        data = await _post(
            self._transport, self._host, self._path, headers, body, self._timeout
        )
        choices = data.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else {}
        message = first.get("message") if isinstance(first, dict) else None
        text = message.get("content") if isinstance(message, dict) else None
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return Reply(
            text if isinstance(text, str) else "",
            _count(usage.get("prompt_tokens")),
            _count(usage.get("completion_tokens")),
        )
