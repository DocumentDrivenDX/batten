"""Listing: native pages walked depth first, state held in a process-local, owner-bound cursor."""

from __future__ import annotations

import json
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime

from batten.storage import KeyEntry, ListEntry, ListPage, StorageError

from ._api import FilesApi
from ._core import Core
from ._errors import drain, refusal
from ._keys import RESERVED, directory_path, segments
from ._scope import CURRENT, Scope


@dataclass
class Entry:
    name: str
    directory: bool
    size: int | None
    modified: str | None


@dataclass
class Frame:
    prefix: str
    token: str | None = None
    entries: deque[Entry] = field(default_factory=deque)
    fetched: bool = False
    done: bool = False


@dataclass
class Cursor:
    owner: str
    options: tuple[str, bool, str, int]
    frames: list[Frame]
    expiry: float
    busy: bool = False


def _stamp(millis: object) -> str | None:
    if not isinstance(millis, (int, float)):
        return None
    return datetime.fromtimestamp(millis / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _entries(page: dict[str, object]) -> deque[Entry]:
    found: deque[Entry] = deque()
    contents = page.get("contents", [])
    for raw in contents if isinstance(contents, list) else []:
        name = raw.get("name") if isinstance(raw, dict) else None
        if not isinstance(name, str) or not name or "/" in name:
            raise StorageError("io_failure")
        size = raw.get("file_size")
        found.append(
            Entry(
                name,
                bool(raw.get("is_directory")),
                size if isinstance(size, int) else None,
                _stamp(raw.get("last_modified")),
            )
        )
    return found


Items = list[KeyEntry | ListEntry]
Prefixes = list[str]


class Listing:
    def __init__(self, core: Core) -> None:
        self.core = core
        self.cursors: dict[str, Cursor] = {}

    async def _fetch(
        self, scope: Scope, api: FilesApi, frame: Frame, size: int
    ) -> None:
        path = directory_path(self.core.root, frame.prefix, self.core.limits)
        query = {"page_size": str(size)}
        if frame.token:
            query["page_token"] = frame.token
        response = await self.core.idempotent(scope, api, "GET", path, query=query)
        try:
            if response.status == 404:
                frame.done, frame.fetched = True, True
                return
            if response.status != 200:
                raise refusal(response.status)
            try:
                page = json.loads(response.read(1 << 22) or b"{}")
            except ValueError:
                raise StorageError("io_failure") from None
        finally:
            drain(response)
        if not isinstance(page, dict):
            raise StorageError("io_failure")
        frame.entries = _entries(page)
        token = page.get("next_page_token")
        frame.token = token if isinstance(token, str) and token else None
        frame.done = frame.token is None
        frame.fetched = True

    def _cursor(
        self, scope: Scope, options: tuple[str, bool, str, int], token: str | None
    ) -> tuple[str, Cursor]:
        now = time.monotonic()
        if token is not None:
            held = self.cursors.get(token)
            if (
                held is None
                or held.owner != scope.authority.identity
                or held.options != options
                or held.busy
            ):
                raise StorageError("cursor_invalid")
            if now >= held.expiry:
                del self.cursors[token]
                raise StorageError("cursor_expired")
            return token, held
        for old in [
            t for t, c in self.cursors.items() if not c.busy and now >= c.expiry
        ]:
            del self.cursors[old]
        if len(self.cursors) >= self.core.limits.max_active_transfers:
            raise StorageError("limit_exceeded")
        fresh = Cursor(
            scope.authority.identity,
            options,
            [Frame(options[0])],
            now + self.core.limits.cursor_ttl_seconds,
        )
        return uuid.uuid4().hex, fresh

    async def list(
        self,
        scope: Scope,
        prefix: str,
        recursive: bool,
        detail: str,
        cursor: str | None,
        limit: int,
    ) -> ListPage:
        limits = self.core.limits
        if not 0 < limit <= limits.max_page_items or detail not in {"keys", "basic"}:
            raise StorageError("invalid_request")
        if prefix:
            if not prefix.endswith("/"):
                raise StorageError("invalid_key")
            segments(prefix[:-1], limits)
        token, state = self._cursor(scope, (prefix, recursive, detail, limit), cursor)
        api = await scope.resolve()
        state.busy = True
        try:
            items, prefixes = await self._walk(scope, api, state, limit)
        except BaseException:
            self.cursors.pop(token, None)
            raise
        finally:
            state.busy = False
        self.cursors.pop(token, None)
        if state.frames:
            token = uuid.uuid4().hex
            state.expiry = time.monotonic() + limits.cursor_ttl_seconds
            self.cursors[token] = state
            return ListPage(tuple(items), tuple(prefixes), token)
        return ListPage(tuple(items), tuple(prefixes), None)

    async def _more(
        self, scope: Scope, api: FilesApi, state: Cursor, requests: int
    ) -> bool:
        """Make the top frame readable (fetch a page or drop it); False when out of budget."""
        frame = state.frames[-1]
        if frame.done:
            state.frames.pop()
            return True
        if requests >= self.core.limits.max_backend_requests_per_page:
            return False
        size = min(
            self.core.limits.max_scan_entries, self.core.source.bounds.max_list_page
        )
        await self._fetch(scope, api, frame, size)
        return True

    async def _entry(
        self, scope: Scope, state: Cursor, entry: Entry
    ) -> KeyEntry | ListEntry | str | None:
        """One native entry as an item, a common prefix, a descent (None) or a skip (None)."""
        frame = state.frames[-1]
        _, recursive, detail, _ = state.options
        key = frame.prefix + entry.name
        # A colon makes the key unreachable through stat and delete, so never list it.
        if ":" in entry.name or (entry.name == RESERVED and not frame.prefix):
            return None
        try:
            await scope.authorize("list", key + "/" if entry.directory else key)
        except StorageError as error:
            if error.code != "denied":
                raise
            return None
        if entry.directory and recursive:
            if len(state.frames) > self.core.limits.max_depth:
                raise StorageError("limit_exceeded")
            state.frames.append(Frame(key + "/"))
            return None
        if entry.directory:
            return key + "/"
        if detail == "keys":
            return KeyEntry(key)
        return ListEntry(key, entry.size, entry.modified, None, None)

    async def _walk(
        self, scope: Scope, api: FilesApi, state: Cursor, limit: int
    ) -> tuple[Items, Prefixes]:
        items: Items = []
        prefixes: Prefixes = []
        requests, scanned = 0, 0
        while state.frames and len(items) + len(prefixes) < limit:
            if not state.frames[-1].entries:
                requests += 1
                if not await self._more(scope, api, state, requests - 1):
                    break
                continue
            if scanned >= self.core.limits.max_scan_entries:
                break
            scanned += 1
            found = await self._entry(scope, state, state.frames[-1].entries.popleft())
            if isinstance(found, str):
                prefixes.append(found)
            elif found is not None:
                items.append(found)
        attempt = CURRENT.get()
        if attempt is not None:
            attempt.count("scanned_entries", scanned)
            attempt.count("returned_items", len(items) + len(prefixes))
        return items, prefixes
