"""Storage in table version 1: the `ObjectStore` methods of `storage(resource)`.

`write`, `read`, `stat`, `list` and `delete` keep the Python names and keyword arguments.
`read` is `open_read` collected into one reply: bytes travel as base64, and a read whose
bytes would not fit in one message is refused with `message_limit`. Multipart uploads are
not in version 1."""

from __future__ import annotations

import base64
import binascii
from dataclasses import asdict
from typing import cast

from batten.capabilities import Context
from batten.storage import (
    Absent,
    Any,
    Digest,
    Matches,
    ObjectStore,
    ReadCondition,
    StorageError,
    WriteCondition,
)

from ._args import (
    Args,
    fields,
    flag,
    integer,
    optional_integer,
    optional_text,
    text,
)
from ._wire import Refused

KEY = frozenset({"resource", "key"})


def _store(context: Context, resource: str) -> ObjectStore:
    opener = getattr(context, "storage", None)
    if opener is None:
        raise StorageError("capability_unavailable")
    return cast(ObjectStore, opener(resource))


def _condition(value: object, allowed: frozenset[str]) -> Any | Absent | Matches | None:
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("kind") not in allowed:
        raise Refused("invalid_request")
    kind = value["kind"]
    if kind == "matches":
        version = value.get("version")
        if set(value) != {"kind", "version"} or not isinstance(version, str):
            raise Refused("invalid_request")
        return Matches(version)
    if set(value) != {"kind"}:
        raise Refused("invalid_request")
    return Any() if kind == "any" else Absent()


def _read_condition(args: Args) -> ReadCondition:
    found = _condition(args.get("condition"), frozenset({"any", "matches"}))
    return cast(ReadCondition, found or Any())


def _write_condition(args: Args) -> WriteCondition:
    found = _condition(args.get("condition"), frozenset({"any", "absent", "matches"}))
    return found or Absent()


def _digest(args: Args) -> Digest | None:
    value = args.get("expected_digest")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"algorithm", "hex"}:
        raise Refused("invalid_request")
    return Digest(text(value, "algorithm"), text(value, "hex"))


def _bytes(args: Args) -> bytes:
    try:
        return base64.b64decode(text(args, "data"), validate=True)
    except binascii.Error:
        raise Refused("invalid_request") from None


async def write(context: Context, raw: object) -> object:
    args = fields(raw, KEY | {"data"}, frozenset({"condition", "expected_digest"}))
    store = _store(context, text(args, "resource"))
    receipt = await store.write(
        text(args, "key"),
        _bytes(args),
        condition=_write_condition(args),
        expected_digest=_digest(args),
    )
    return asdict(receipt)


async def read(context: Context, raw: object, budget: int) -> object:
    extra = frozenset({"offset", "length", "condition", "expected_digest"})
    args = fields(raw, KEY, extra)
    store = _store(context, text(args, "resource"))
    data = bytearray()
    async with store.open_read(
        text(args, "key"),
        offset=integer(args, "offset", 0),
        length=optional_integer(args, "length"),
        condition=_read_condition(args),
        expected_digest=_digest(args),
    ) as reader:
        async for chunk in reader:
            data += chunk
            if len(data) > budget:
                raise Refused("message_limit")
        verification = reader.verification
        return {
            "info": asdict(reader.info),
            "selection": asdict(reader.selection),
            "verification": None if verification is None else asdict(verification),
            "data": base64.b64encode(bytes(data)).decode(),
        }


async def stat(context: Context, raw: object) -> object:
    args = fields(raw, KEY, frozenset({"condition"}))
    store = _store(context, text(args, "resource"))
    info = await store.stat(text(args, "key"), condition=_read_condition(args))
    return asdict(info)


async def delete(context: Context, raw: object) -> object:
    args = fields(raw, KEY, frozenset({"condition"}))
    store = _store(context, text(args, "resource"))
    receipt = await store.delete(text(args, "key"), condition=_read_condition(args))
    return asdict(receipt)


async def listing(context: Context, raw: object) -> object:
    extra = frozenset({"prefix", "recursive", "detail", "cursor"})
    args = fields(raw, frozenset({"resource", "limit"}), extra)
    store = _store(context, text(args, "resource"))
    page = await store.list(
        prefix=optional_text(args, "prefix", "") or "",
        recursive=flag(args, "recursive"),
        detail=optional_text(args, "detail", "keys") or "keys",
        cursor=optional_text(args, "cursor"),
        limit=integer(args, "limit"),
    )
    return asdict(page)
