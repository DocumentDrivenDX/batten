"""The storage protocol a provider implements; every method raises `MessagingError`."""

from __future__ import annotations

from typing import Protocol

from ._values import (
    Delivery,
    LeaseReceipt,
    Limits,
    OutgoingMessage,
    PublicationReceipt,
    Requirement,
    SettlementReceipt,
)


class Store(Protocol):
    async def publish(
        self,
        requirement: Requirement,
        message: OutgoingMessage,
        publisher: str,
        limits: Limits,
    ) -> PublicationReceipt: ...

    async def lookup(
        self, requirement: Requirement, message_id: str
    ) -> PublicationReceipt | None: ...

    async def receive(
        self,
        requirement: Requirement,
        subscription: str,
        limit: int,
        wait_ms: int,
        visibility_ms: int,
        limits: Limits,
    ) -> tuple[Delivery, ...]: ...

    async def settle(
        self,
        requirement: Requirement,
        subscription: str,
        receipt: str,
        method: str,
        reason: str,
        delay_ms: int,
        limits: Limits,
    ) -> SettlementReceipt: ...

    async def extend(
        self,
        requirement: Requirement,
        subscription: str,
        receipt: str,
        visibility_ms: int,
        limits: Limits,
    ) -> LeaseReceipt: ...
