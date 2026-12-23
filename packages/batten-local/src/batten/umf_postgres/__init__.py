"""Thin original-UMF transport adapter; compilation and persistence stay upstream."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from batten.contracts import Actor, Identity, add_attribute

if TYPE_CHECKING:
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

    def for_identity(self, identity: Any) -> AuthenticatedTransport: ...


Identify = Callable[[Actor], Any]
"""Who a call is for, as UMF's session takes it, or None to refuse it. Anything but a person
statement is refused: batch work never goes through the provider."""


def _signable(identity: Any, local: bool) -> bool:
    """A person statement by permanent id, with no groups: what a host may sign for a call.
    A `local:` id only where `local`, on the local host."""
    from umf_access.unified.signed_identity import IdentityStatement

    from .signing import permanent_id

    return (
        isinstance(identity, IdentityStatement)
        and identity.kind == "person"
        and isinstance(identity.subject, str)
        and permanent_id(identity.subject, local=local)
        and not identity.groups
    )


def table_request(
    native: NativeBinding,
    operation: str,
    inputs: Mapping[str, object],
    *,
    key: str | None,
    mutation: bool,
    phase: str = "invoke",
    cursor: str | None = None,
    size: int | None = None,
) -> dict[str, object]:
    call: dict[str, object] = {"kind": "single", "inputs": dict(inputs)}
    if cursor is not None:
        call["cursor"] = cursor
    if size is not None:
        call["size"] = size
    return {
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


class UmfTableProvider:
    """The `TablePort` an application's execution holds: it only ever acts as a person.
    The commands in `reserved`, the writes of the application's batch actor, are refused here
    for every actor. `LocalTables.batch` and `HostedTables.batch` run them, for the host to
    bind. A read the batch actor also uses is not reserved: here it runs as the person.

    A local job's actor is of kind `batch` and names a declared person, so it acts as that
    person. One that names nobody here, such as the application's batch actor, is refused.

    `identify` says who a call is for when the host signs it (a shared installation, SD-035
    3.3); the signed subject is then added to the call's audit frames as `subject`. Only a
    provider made with `local`, the local host's, signs a development identity's `local:` id;
    it learns the installation's profile when it opens, and is given `identify` then, by
    `sign`. Every other provider refuses `sign`."""

    def __init__(
        self,
        factory: Callable[[], NativeBinding],
        authority: Identity,
        reserved: frozenset[str] = frozenset(),
        identify: Identify | None = None,
        *,
        local: bool = False,
    ):
        if local and identify is not None:
            raise ValueError("the local host's provider is given `identify` by `sign`")
        self._factory, self._authority = factory, authority
        self._reserved = reserved
        self._identify = identify
        self._local = local
        self._native: NativeBinding | None = None

    def sign(self, identify: Identify) -> None:
        """On the local host's provider, sign every call from now on for whom `identify` names,
        a development identity's `local:` id included (SD-035 3.8). Before it is prepared only."""
        if not self._local:
            raise RuntimeError("only the local host's provider is told to sign")
        if self._native is not None:
            raise RuntimeError("the provider already serves calls")
        self._identify = identify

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
        if operation in self._reserved or not await self._authority.check(
            actor, "tables." + operation
        ):
            return {"error": {"code": "DENIED"}}
        native = self._native
        if native is None:
            raise RuntimeError("provider is not prepared")
        from umf_access.unified import SessionError, SessionIdentity

        request = table_request(
            native,
            operation,
            inputs,
            key=key,
            phase=phase,
            mutation=mutation,
            cursor=cursor,
            size=size,
        )
        if self._identify is not None:
            identity = self._identify(actor)
            if not _signable(identity, self._local):
                return {"error": {"code": "DENIED"}}
            add_attribute("subject", identity.subject)
        else:
            identity = SessionIdentity("person", actor.subject)
        try:
            person = native.for_identity(identity)
        except SessionError:
            if actor.kind != "batch":
                raise
            return {"error": {"code": "DENIED"}}
        return await person.execute(request)

    async def aclose(self) -> None:
        self._native = None


def create_umf_provider(
    factory: Callable[[], NativeBinding],
    authority: Identity,
    reserved: frozenset[str] = frozenset(),
    identify: Identify | None = None,
    *,
    local: bool = False,
) -> UmfTableProvider:
    return UmfTableProvider(factory, authority, reserved, identify, local=local)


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
    "Identify",
    "NativeBinding",
    "UmfTableProvider",
    "create_umf_provider",
]
