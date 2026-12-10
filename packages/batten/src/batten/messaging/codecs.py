"""A `json-utf8` payload codec: one UTF-8 JSON instance, no BOM, no duplicate keys.

It checks encoding and well-formedness only. It does not validate against a UMF JSON
Schema, so it is not the qualified codec the contract calls for.
"""

from __future__ import annotations

import json

from batten.messaging import MessagingError

__all__ = ["JsonUtf8Codec"]


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("duplicate key")
        found[key] = value
    return found


class JsonUtf8Codec:
    async def encode(self, profile: str, value: object) -> bytes:
        try:
            return json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
        except (TypeError, ValueError):
            raise MessagingError("payload_invalid") from None

    async def decode(self, profile: str, body: bytes) -> object:
        await self.validate(profile, body)
        return json.loads(body.decode())

    async def validate(self, profile: str, body: bytes) -> None:
        try:
            text = body.decode("utf-8")
            if text.startswith("﻿"):
                raise ValueError("byte order mark")
            json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_refuse)
        except (UnicodeDecodeError, ValueError):
            raise MessagingError("payload_invalid") from None


def _refuse(name: str) -> object:
    raise ValueError(name)
