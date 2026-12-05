"""Declared-only reads and actions over an ontology backend (CONTRACT-019)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Protocol, TypeVar

from batten.contracts import Actor

from ._values import CONSISTENCY, OntologyError, OntologySpec, Receipt, Rows

MAX_LIMIT = 1000
T = TypeVar("T")


class Backend(Protocol):
    """Runs one call as `actor`. A real backend maps the actor to that person's credential."""

    async def read(
        self,
        actor: Actor,
        module: str,
        statement: str,
        params: Mapping[str, object],
        *,
        limit: int,
        consistency: str,
    ) -> Rows: ...

    async def invoke(
        self,
        actor: Actor,
        action: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
    ) -> Receipt: ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


class Ontology:
    def __init__(
        self,
        spec: OntologySpec,
        backend: Backend,
        actor: Actor,
        authority: Authority | None,
    ) -> None:
        self._spec, self._backend = spec, backend
        self._actor, self._authority = actor, authority

    async def read(
        self,
        module: str,
        statement: str,
        params: Mapping[str, object] | None = None,
        *,
        limit: int = 50,
        consistency: str | None = None,
    ) -> Rows:
        if module not in self._spec.modules:
            raise OntologyError("unknown_ontology_item", module)
        level = consistency or self._spec.consistency
        if (
            level not in CONSISTENCY
            or type(limit) is not int
            or not 1 <= limit <= MAX_LIMIT
            or not statement.strip()
        ):
            raise OntologyError("invalid_request", module)
        return await self._run(
            f"read:{module}",
            False,
            lambda: self._backend.read(
                self._actor,
                module,
                statement,
                params or {},
                limit=limit,
                consistency=level,
            ),
        )

    async def invoke(
        self,
        action: str,
        inputs: Mapping[str, object],
        *,
        key: str | None = None,
    ) -> Receipt:
        if action not in self._spec.actions:
            raise OntologyError("unknown_ontology_item", action)
        return await self._run(
            f"invoke:{action}",
            True,
            lambda: self._backend.invoke(self._actor, action, inputs, key=key),
        )

    async def _run(
        self, name: str, mutation: bool, call: Callable[[], Awaitable[T]]
    ) -> T:
        operation = f"ontology:{name}"
        outcome = "ok"
        try:
            if self._authority is not None:
                await self._authority.check(operation)
            return await call()
        except OntologyError as error:
            outcome = error.code
            raise
        finally:
            if self._authority is not None:
                await self._authority.observe(operation, outcome, mutation)


class OntologyContext(Protocol):
    def ontology(self) -> Ontology: ...


def ontology(context: OntologyContext) -> Ontology:
    return context.ontology()


def create_ontology(
    spec: OntologySpec,
    backend: Backend,
    actor: Actor,
    authority: Authority | None = None,
) -> Ontology:
    return Ontology(spec, backend, actor, authority)
