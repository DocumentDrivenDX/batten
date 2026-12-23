"""Objects whose keys the host chose: one namespace that a key from anyone else cannot reach.

A store that cannot refuse to replace an object is safe to write without a condition only
where nobody else can write. The host keeps that place: an application holds an opaque id."""

from __future__ import annotations

import re
import secrets
from contextlib import AbstractAsyncContextManager
from dataclasses import replace

from ._protocols import ObjectRead, ObjectStore
from ._values import DeleteReceipt, ObjectInfo, StorageError

ASSIGNED_NAMESPACE = ".batten-assigned"
_ID = re.compile(r"[0-9a-f]{32}")


def new_assigned_id() -> str:
    return secrets.token_hex(16)


def assigned_key(object_id: str) -> str:
    """The key behind an id, or `invalid_key`. Only the host asks for it."""
    if not _ID.fullmatch(object_id):
        raise StorageError("invalid_key")
    return f"{ASSIGNED_NAMESPACE}/{object_id}"


def in_assigned_namespace(key: str) -> bool:
    """Whether a key or list prefix names the namespace, at any depth: another resource may
    be bound to a directory above it."""
    return ASSIGNED_NAMESPACE in key.split("/")


class AssignedObjects:
    """What an application may do with the objects it holds ids for. It cannot write one."""

    def __init__(self, store: ObjectStore) -> None:
        self._store = store

    def open_read(
        self, object_id: str, *, offset: int = 0, length: int | None = None
    ) -> AbstractAsyncContextManager[ObjectRead]:
        key = assigned_key(object_id)
        return self._store.open_read(key, offset=offset, length=length)

    async def stat(self, object_id: str) -> ObjectInfo:
        found = await self._store.stat(assigned_key(object_id))
        return replace(found, key=object_id)

    async def delete(self, object_id: str) -> DeleteReceipt:
        return await self._store.delete(assigned_key(object_id))

    async def aclose(self) -> None:
        await self._store.aclose()
