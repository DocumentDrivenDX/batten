"""Thin original-UMF transport adapter; compilation and persistence stay upstream."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Literal, Protocol

from batten.contracts import Actor, Identity
from batten.tables.batch import BatchDeclaration

from ._batch import UmfBatchTables

if TYPE_CHECKING:
    from umf_access.unified import SessionIdentity

    from .generated_batch import (
        GeneratedBatchBinding,
        GeneratedBatchExecution,
        GeneratedBatchRequest,
    )
    from .generated_command import GeneratedCommandExecution, GeneratedCommandRoute
    from .generated_relationship import (
        GeneratedRelationshipRoute,
        GeneratedRelationships,
    )
    from .generated_table import GeneratedTableBinding, GeneratedTableExecution


def __getattr__(name: str) -> object:
    """Resolve generated exports only when the generated provider is selected."""
    if name in {
        "GeneratedBatchBinding",
        "GeneratedBatchExecution",
        "GeneratedBatchRequest",
    }:
        from . import generated_batch

        return getattr(generated_batch, name)
    if name in {"GeneratedCommandExecution", "GeneratedCommandRoute"}:
        from . import generated_command

        return getattr(generated_command, name)
    if name in {"GeneratedRelationshipRoute", "GeneratedRelationships"}:
        from . import generated_relationship

        return getattr(generated_relationship, name)
    if name in {"GeneratedTableBinding", "GeneratedTableExecution"}:
        from . import generated_table

        return getattr(generated_table, name)
    raise AttributeError(name)


class AuthenticatedTransport(Protocol):
    async def execute(self, request: dict[str, object]) -> dict[str, object]: ...


class NativeBinding(Protocol):
    schema: str
    module: str

    def for_identity(self, identity: SessionIdentity) -> AuthenticatedTransport: ...


class UmfTableProvider:
    """Runs a person's commands as that person. Commands declared as batch commands are
    refused here for every actor; `batch` is the only way to run them."""

    def __init__(
        self,
        factory: Callable[[], NativeBinding],
        authority: Identity,
        batch: BatchDeclaration | None = None,
    ):
        self._factory, self._authority = factory, authority
        self.batch = UmfBatchTables(self._send, batch)
        self._native: NativeBinding | None = None

    async def prepare(self) -> None:
        if self._native is None:
            self._native = await asyncio.to_thread(self._factory)

    async def execute(
        self,
        actor: Actor,
        operation: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
        phase: str,
        mutation: bool,
        cursor: str | None = None,
        size: int | None = None,
    ) -> Mapping[str, object]:
        if operation in self.batch.operations or not await self._authority.check(
            actor, "tables." + operation
        ):
            return {"error": {"code": "DENIED"}}
        return await self._send(
            "person",
            actor.subject,
            operation,
            inputs,
            key=key,
            phase=phase,
            mutation=mutation,
            cursor=cursor,
            size=size,
        )

    async def _send(
        self,
        kind: Literal["person", "batch"],
        subject: str,
        operation: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
        mutation: bool,
        phase: str = "invoke",
        cursor: str | None = None,
        size: int | None = None,
    ) -> Mapping[str, object]:
        native = self._native
        if native is None:
            raise RuntimeError("provider is not prepared")
        from umf_access.unified import SessionIdentity

        call: dict[str, object] = {"kind": "single", "inputs": dict(inputs)}
        if cursor is not None:
            call["cursor"] = cursor
        if size is not None:
            call["size"] = size
        request: dict[str, object] = {
            "contract": "umf.access/1",
            "schema": native.schema,
            "kind": "table",
            "module": native.module,
            "operation": operation,
            "call": call,
            "phase": phase,
            "mutation": mutation,
            "idempotency_key": key,
        }
        return await native.for_identity(SessionIdentity(kind, subject)).execute(
            request
        )

    async def aclose(self) -> None:
        self._native = None


def create_umf_provider(
    factory: Callable[[], NativeBinding],
    authority: Identity,
    batch: BatchDeclaration | None = None,
) -> UmfTableProvider:
    return UmfTableProvider(factory, authority, batch)


__all__ = [
    "AuthenticatedTransport",
    "GeneratedBatchBinding",
    "GeneratedBatchExecution",
    "GeneratedBatchRequest",
    "GeneratedCommandExecution",
    "GeneratedCommandRoute",
    "GeneratedRelationshipRoute",
    "GeneratedRelationships",
    "GeneratedTableBinding",
    "GeneratedTableExecution",
    "NativeBinding",
    "UmfTableProvider",
    "create_umf_provider",
]
