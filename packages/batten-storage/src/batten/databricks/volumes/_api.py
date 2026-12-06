"""The Files API port: one blocking request method, so any transport can stand behind it.

The adapter never imports an SDK. A host supplies a `FilesApi` (see
`batten.hosting.databricks._files`); tests supply `FakeFilesApi`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class FilesBounds:
    """What the native API enforces, reported by the transport (never defaults for a host)."""

    api: str = "3.0"
    min_part_bytes: int = 5 * 1024 * 1024
    max_part_bytes: int = 4000 * 1024 * 1024
    max_parts: int = 10_000
    max_list_page: int = 1000
    max_object_bytes: int = 5000 * 1024 * 1024


class FilesResponse(Protocol):
    """A status, lower-case headers and a body read in bounded pieces."""

    @property
    def status(self) -> int: ...

    @property
    def headers(self) -> Mapping[str, str]: ...

    def read(self, size: int = -1) -> bytes: ...
    def close(self) -> None: ...


class FilesApi(Protocol):
    """One request. `path` is relative to the API root: `files/Volumes/c/s/v/a` or
    `directories/Volumes/c/s/v`, already percent-encoded. The transport adds the API prefix,
    authentication and `Content-Length`, never retries, and raises `OSError` (including
    `TimeoutError`) when no response arrived."""

    @property
    def bounds(self) -> FilesBounds: ...

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float,
    ) -> FilesResponse: ...


class FilesSource(Protocol):
    """Where the credential comes from. `None` means this caller has none and is refused."""

    @property
    def bounds(self) -> FilesBounds: ...

    @property
    def mode(self) -> str: ...

    async def files_api(self, subject: str, kind: str) -> FilesApi | None: ...


class AppSource:
    """The application's own service principal: one shared `FilesApi`, any caller."""

    mode = "app"

    def __init__(self, api: FilesApi) -> None:
        self._api = api

    @property
    def bounds(self) -> FilesBounds:
        return self._api.bounds

    async def files_api(self, subject: str, kind: str) -> FilesApi | None:
        return self._api


class PersonSource:
    """The signed-in person's own credential, supplied per call by the host.

    There is nobody to act as outside a request, so a background job, a batch or a service
    caller is refused (`denied`, nothing sent), and so is a person whose token the host no
    longer has. A token is valid for the request that carried it: an upload that spans requests
    gets a fresh `FilesApi` for each call, and one that outlives its token fails `denied` until
    the person is back."""

    mode = "person"

    def __init__(
        self,
        bounds: FilesBounds,
        api_for: Callable[[str], Awaitable[FilesApi | None]],
    ) -> None:
        self._bounds, self._api_for = bounds, api_for

    @property
    def bounds(self) -> FilesBounds:
        return self._bounds

    async def files_api(self, subject: str, kind: str) -> FilesApi | None:
        if kind != "person" or not subject:
            return None
        return await self._api_for(subject)


@runtime_checkable
class ActorAuthority(Protocol):
    """An authority that also names who is acting, so a per-person credential can be found.
    `kind` is `person`, `service` or `batch`; only a person has a forwarded token."""

    subject: str
    kind: str
