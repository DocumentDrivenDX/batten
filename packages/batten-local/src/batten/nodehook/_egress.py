"""Egress in table version 1: `connection(id).request(...)` on the call's own context.

The credential, if the connection has one, is attached on the host side by the egress
client; nothing secret is in the request arguments or the reply."""

from __future__ import annotations

import base64
import json

from batten.capabilities import Context
from batten.network.egress import Response

from ._args import fields, optional_text, strings, text
from ._wire import Message

REQUEST = frozenset({"connection", "method", "path"})
OPTIONS = frozenset({"query", "json", "headers"})


def _no_constant(name: str) -> object:
    raise ValueError(name)


async def request(context: Context, raw: object) -> object:
    args = fields(raw, REQUEST, OPTIONS)
    connection = context.egress().connection(text(args, "connection"))
    response = await connection.request(
        text(args, "method"),
        text(args, "path"),
        query=strings(args, "query"),
        json=args.get("json"),
        headers=strings(args, "headers"),
    )
    return reply(response)


def reply(response: Response) -> Message:
    """Status and headers, and the body as `json` when it is JSON, else `text`, else `base64`."""
    value: Message = {"status": response.status, "headers": dict(response.headers)}
    lowered = {key.lower(): item for key, item in response.headers.items()}
    kind = optional_text(lowered, "content-type") or ""
    if "json" in kind:
        try:
            value["json"] = json.loads(response.body, parse_constant=_no_constant)
            return value
        except (ValueError, UnicodeDecodeError, RecursionError):
            pass
    try:
        value["text"] = response.body.decode("utf-8")
    except UnicodeDecodeError:
        value["base64"] = base64.b64encode(response.body).decode()
    return value
