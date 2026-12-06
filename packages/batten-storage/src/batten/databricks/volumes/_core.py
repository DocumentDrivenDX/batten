"""What one provider shares between its stores: bounds, native calls with bounded retry."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from batten.storage import Limits, ProviderProfile, StorageError

from ._api import ActorAuthority, FilesApi, FilesResponse, FilesSource
from ._journal import UploadJournal
from ._scope import CURRENT, Scope

RETRYABLE = frozenset({429, 500, 502, 503, 504})
PARENTS = 256


@dataclass
class Core:
    source: FilesSource
    root: str
    limits: Limits
    profile: ProviderProfile
    clock: Callable[[], float]
    journal: UploadJournal
    semaphore: asyncio.Semaphore
    ready: bool = False
    parents: set[tuple[str, str]] = field(default_factory=set)
    scopes: set[Scope] = field(default_factory=set)

    async def idempotent(
        self,
        scope: Scope,
        api: FilesApi,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> FilesResponse:
        """A read-class request, retried under the attempt's one deadline, then `unavailable`."""
        attempt = CURRENT.get()
        if attempt is None:
            raise StorageError("io_failure")
        tries = 0
        while True:
            try:
                response = await scope.call(
                    api, method, path, query=query, headers=headers
                )
            except StorageError as error:
                if (
                    error.code not in {"io_failure", "timeout"}
                    or time.monotonic() >= attempt.deadline
                ):
                    raise
                failure = error
            else:
                if response.status not in RETRYABLE:
                    return response
                response.close()
                failure = StorageError("unavailable")
            tries += 1
            if tries > self.limits.max_retry_attempts:
                raise StorageError("unavailable") from failure
            attempt.count("retry_attempts")

    async def ensure_parent(self, scope: Scope, api: FilesApi, file_path_: str) -> None:
        """Create missing ancestors (`mkdir -p`, idempotent); remember the last few made per actor (a directory one person's token made proves nothing for another's)."""
        head, _, _ = file_path_.rpartition("/")
        directory = "directories" + head.removeprefix("files")
        actor = scope.authority
        who = (actor.subject if isinstance(actor, ActorAuthority) else "", directory)
        if who in self.parents:
            return
        response = await scope.call(api, "PUT", directory)
        try:
            if not 200 <= response.status < 300:
                from ._errors import refusal

                raise refusal(response.status)
        finally:
            response.close()
        if len(self.parents) >= PARENTS:
            self.parents.clear()
        self.parents.add(who)
