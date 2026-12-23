"""What a request lends to the turn it starts; Tether runs the turn in a copy of the
request's context.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from typing import Any, cast

from tether.client import Actor, Answer, ClientProtocol, ClientProvider, TurnHandle

LOG = logging.getLogger("batten.tether")

Lend = Callable[[], AbstractContextManager[Callable[[], None]]]


class LendingClient:
    def __init__(
        self, client: ClientProtocol, lend: Lend, watching: set[asyncio.Task[None]]
    ) -> None:
        self._client, self._lend, self._watching = client, lend, watching

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    async def send(self, session_id: str, text: str, **given: Any) -> TurnHandle:
        started = await self._lent(self._client.send(session_id, text, **given))
        return cast(TurnHandle, started)

    async def confirm(
        self, session_id: str, invocation_id: str, answer: Answer
    ) -> TurnHandle | None:
        return await self._lent(self._client.confirm(session_id, invocation_id, answer))

    async def resume(self, session_id: str) -> TurnHandle:
        return cast(TurnHandle, await self._lent(self._client.resume(session_id)))

    async def _lent(self, starting: Awaitable[TurnHandle | None]) -> TurnHandle | None:
        with self._lend() as give_back:
            try:
                handle = await starting
            except BaseException:
                give_back()
                raise
        if handle is None:
            give_back()
            return None
        task = asyncio.create_task(_until_ended(handle, give_back))
        self._watching.add(task)
        task.add_done_callback(self._watching.discard)
        return handle


async def _until_ended(handle: TurnHandle, give_back: Callable[[], None]) -> None:
    try:
        await handle.result()
    except Exception as error:
        LOG.info("turn ended without a result: %s", type(error).__name__)
    finally:
        give_back()


def lending(clients: ClientProvider, lend: Lend) -> ClientProvider:
    watching: set[asyncio.Task[None]] = set()

    def client(actor: Actor) -> ClientProtocol:
        return cast(ClientProtocol, LendingClient(clients(actor), lend, watching))

    return client
