from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from batten.messaging import Delivery, Limits, MessagingError, Requirement
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.messaging import PostgresMessageStore

from . import _emit

Handler = Callable[[str, str, Delivery], Awaitable[None]]
MAINTAIN_EVERY_S = 60.0


class Reject(Exception):
    pass


class OutboxConsumer:
    def __init__(
        self,
        conninfo: str,
        channels: Mapping[str, Mapping[str, Any]],
        handler: Handler,
        *,
        limits: Limits = Limits(),
        batch: int = 10,
        visibility_ms: int = 30_000,
        retry_delay_ms: int = 1_000,
    ) -> None:
        if not 1 <= batch <= limits.max_batch:
            raise ValueError("batch is within the limits' max_batch")
        self._resources: dict[str, Requirement] = {
            r.resource: r for r in _emit.requirements(channels).values()
        }
        self._source = ConnectionSource(
            SourceSettings(conninfo, schema=_emit.SCHEMA), name="batten.outbox"
        )
        self._store = PostgresMessageStore(self._source, _emit.SCOPE)
        self._handler, self._limits, self._batch = handler, limits, batch
        self._visibility_ms, self._retry_ms = visibility_ms, retry_delay_ms

    async def drain(self) -> int:
        handled = 0
        for resource, requirement in self._resources.items():
            for subscription in requirement.subscriptions:
                found = await self._store.receive(
                    requirement,
                    subscription,
                    self._batch,
                    0,
                    self._visibility_ms,
                    self._limits,
                )
                for delivery in found:
                    await self._settle(requirement, resource, subscription, delivery)
                handled += len(found)
        return handled

    async def _settle(
        self,
        requirement: Requirement,
        resource: str,
        subscription: str,
        delivery: Delivery,
    ) -> None:
        method, reason, delay = "ack", "handled", 0
        try:
            await self._handler(resource, subscription, delivery)
        except Reject:
            method, reason = "reject", "handler_rejected"
        except Exception:
            method, reason, delay = "retry", "handler_failed", self._retry_ms
        try:
            await self._store.settle(
                requirement,
                subscription,
                delivery.receipt,
                method,
                reason,
                delay,
                self._limits,
            )
        except MessagingError as error:
            if error.code != "lease_lost":
                raise

    async def run(self, stop: asyncio.Event, idle_s: float = 0.25) -> None:
        last = 0.0
        try:
            while not stop.is_set():
                if time.monotonic() - last >= MAINTAIN_EVERY_S:
                    await self._store.maintain(self._limits)
                    last = time.monotonic()
                if await self.drain() == 0:
                    try:
                        await asyncio.wait_for(stop.wait(), idle_s)
                    except TimeoutError:
                        pass
        finally:
            await self._source.aclose()

    async def aclose(self) -> None:
        await self._source.aclose()


__all__ = ["Handler", "OutboxConsumer", "Reject"]
