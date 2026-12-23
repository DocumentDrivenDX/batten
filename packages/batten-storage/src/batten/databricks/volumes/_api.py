from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class FilesBounds:
    api: str = "3.0"
    min_part_bytes: int = 5 * 1024 * 1024
    max_part_bytes: int = 4000 * 1024 * 1024
    max_parts: int = 10_000
    max_list_page: int = 1000
    max_object_bytes: int = 5000 * 1024 * 1024


class FilesResponse(Protocol):
    @property
    def status(self) -> int: ...

    @property
    def headers(self) -> Mapping[str, str]: ...

    def read(self, size: int = -1) -> bytes: ...
    def close(self) -> None: ...


class FilesApi(Protocol):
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
    @property
    def bounds(self) -> FilesBounds: ...

    @property
    def mode(self) -> str: ...

    async def files_api(self, subject: str, kind: str) -> FilesApi | None: ...


class AppSource:
    mode = "app"

    def __init__(self, api: FilesApi) -> None:
        self._api = api

    @property
    def bounds(self) -> FilesBounds:
        return self._api.bounds

    async def files_api(self, subject: str, kind: str) -> FilesApi | None:
        return self._api


class PersonSource:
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
    subject: str
    kind: str
