"""The upload journal lives in the volume, so an operator can abort what a crash orphaned.

Each open native multipart upload has a small JSON record under `<root>/.batten-uploads/`,
written with the same credential as the upload and removed when the upload ends. The Files
API documents no call that lists in-progress uploads, so without the record an orphaned
upload (a crash, a restart, a forwarded token that expired mid-transfer) could never be found.
`sweep` is the operator's side: run it with a credential that may abort."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

from batten.storage import StorageError

from ._api import FilesApi, FilesResponse
from ._keys import RESERVED, encode

Call = Callable[..., Awaitable[FilesResponse]]


@dataclass(frozen=True, slots=True)
class JournalEntry:
    id: str
    upload_id: str
    path: str
    expires_at: float
    credential: str

    def dump(self) -> bytes:
        return json.dumps(
            {
                "id": self.id,
                "upload_id": self.upload_id,
                "path": self.path,
                "expires_at": self.expires_at,
                "credential": self.credential,
            },
            sort_keys=True,
        ).encode()


class UploadJournal(Protocol):
    """Where open native uploads are written down so they can be found after a crash."""

    async def record(self, call: Call, entry: JournalEntry) -> None: ...
    async def forget(self, call: Call, entry_id: str) -> None: ...


class NoJournal:
    """Writes nothing down, so `sweep` finds nothing: only for tests and throwaway hosts."""

    async def record(self, call: Call, entry: JournalEntry) -> None:
        return None

    async def forget(self, call: Call, entry_id: str) -> None:
        return None


class VolumeJournal:
    """Records in `<root>/.batten-uploads/<id>.json` through the caller's own native calls."""

    def __init__(self, root: str) -> None:
        self.root = root

    def _directory(self) -> str:
        return encode(self.root, [RESERVED])

    def _file(self, entry_id: str) -> str:
        return self._directory() + "/" + quote(entry_id + ".json", safe="")

    async def record(self, call: Call, entry: JournalEntry) -> None:
        made = await call("PUT", "directories" + self._directory())
        made.close()
        if not 200 <= made.status < 300:
            raise StorageError("io_failure")
        response = await call("PUT", "files" + self._file(entry.id), entry.dump())
        response.close()
        if not 200 <= response.status < 300:
            raise StorageError("io_failure")

    async def forget(self, call: Call, entry_id: str) -> None:
        (await call("DELETE", "files" + self._file(entry_id))).close()


@dataclass(frozen=True, slots=True)
class SweepReport:
    aborted: int
    waiting: int
    failed: tuple[str, ...]


def _page(
    api: FilesApi, path: str, token: str | None, timeout: float
) -> dict[str, object]:
    query = {"page_size": "100", **({"page_token": token} if token else {})}
    response = api.request("GET", path, query=query, timeout=timeout)
    try:
        if response.status == 404:
            return {}
        if response.status != 200:
            raise StorageError("io_failure")
        found = json.loads(response.read(1 << 20) or b"{}")
    finally:
        response.close()
    return found if isinstance(found, dict) else {}


def _names(api: FilesApi, root: str, timeout: float) -> list[str]:
    directory = "directories" + encode(root, [RESERVED])
    names: list[str] = []
    token: str | None = None
    while True:
        page = _page(api, directory, token, timeout)
        entries = page.get("contents", [])
        if isinstance(entries, list):
            names += [
                e["name"]
                for e in entries
                if isinstance(e, dict)
                and not e.get("is_directory")
                and str(e.get("name", "")).endswith(".json")
            ]
        next_token = page.get("next_page_token")
        if not next_token:
            return names
        token = str(next_token)


def _entry(api: FilesApi, root: str, name: str, timeout: float) -> Mapping[str, object]:
    path = "files" + encode(root, [RESERVED, name])
    response = api.request("GET", path, timeout=timeout)
    try:
        if response.status != 200:
            return {}
        found = json.loads(response.read(1 << 16) or b"{}")
    except ValueError:
        return {}
    finally:
        response.close()
    return found if isinstance(found, dict) else {}


def sweep(
    api: FilesApi, root: str, now: float, *, dry_run: bool = False, timeout: float = 60
) -> SweepReport:
    """Abort every journaled upload whose time has passed, then remove its record.

    Run by an operator, not by the application. A record whose abort is refused (for example a
    session a person's token created that this credential may not abort) is kept and reported
    by name so the person or an administrator can deal with it. Nothing is reported by key."""
    aborted, waiting, failed = 0, 0, []
    for name in _names(api, root, timeout):
        entry = _entry(api, root, name, timeout)
        path, upload_id, expiry = (
            entry.get("path"),
            entry.get("upload_id"),
            entry.get("expires_at"),
        )
        if not isinstance(path, str) or not isinstance(upload_id, str):
            failed.append(name)
        elif not isinstance(expiry, (int, float)) or expiry > now:
            waiting += 1
        elif dry_run:
            aborted += 1
        elif _abort(api, path, upload_id, timeout):
            api.request(
                "DELETE", "files" + encode(root, [RESERVED, name]), timeout=timeout
            ).close()
            aborted += 1
        else:
            failed.append(name)
    return SweepReport(aborted, waiting, tuple(failed))


def _abort(api: FilesApi, path: str, upload_id: str, timeout: float) -> bool:
    response = api.request(
        "POST",
        path,
        query={"action": "abort-upload", "upload_id": upload_id},
        timeout=timeout,
    )
    response.close()
    return 200 <= response.status < 300 or response.status == 404
