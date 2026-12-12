"""Client for `batten.data.catalog/1` (CONTRACT-017): declared tables, the caller's credential."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol, TypeVar, cast

from batten.contracts import Actor

from ._values import (
    COLUMN,
    Delete,
    GovernedError,
    Insert,
    Operation,
    Result,
    Scalar,
    Select,
    SourceSpec,
    Update,
)

MAX_LIMIT = 1000
MAX_VALUES = 64
T = TypeVar("T")


class Executor(Protocol):
    """Runs one operation with the caller's own credential. It caches nothing.

    An executor that keeps a warehouse choice also accepts `person` on `execute`
    and implements `choose`. The catalog passes the signed-in subject only then.
    """

    async def execute(self, credential: str, operation: Operation) -> Result: ...


class Credentials(Protocol):
    """Host binding: the credential this person holds on the platform, or None."""

    async def credential(self, actor: Actor) -> str | None: ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


def _scalar(value: object) -> Scalar:
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and value != value:
            raise GovernedError("invalid_request", "value")
        return value
    raise GovernedError("invalid_request", "value")


def _mapping(values: object, spec: SourceSpec, allow_empty: bool) -> dict[str, Scalar]:
    if not isinstance(values, Mapping) or len(values) > MAX_VALUES:
        raise GovernedError("invalid_request", "values")
    if not values and not allow_empty:
        raise GovernedError("invalid_request", "values")
    found: dict[str, Scalar] = {}
    for column, value in values.items():
        if not isinstance(column, str) or not COLUMN.fullmatch(column):
            raise GovernedError("invalid_request", "column")
        if spec.columns and column not in spec.columns:
            raise GovernedError("source_refused", "column")
        found[column] = _scalar(value)
    return found


class Source:
    """One declared table. Building it does no I/O."""

    def __init__(self, owner: Catalog, spec: SourceSpec) -> None:
        self._owner, self.spec = owner, spec

    async def query(
        self,
        columns: Sequence[str] | None = None,
        *,
        where: Mapping[str, object] | None = None,
        order_by: Sequence[str] = (),
        limit: int = 100,
    ) -> Result:
        """Rows of the declared table as the caller. `where` is equality, joined by AND.

        An order column may start with `-` for descending. Undeclared columns are refused.
        """
        spec = self.spec
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            raise GovernedError("invalid_request", "limit")
        wanted = tuple(columns) if columns else spec.columns
        for column in (*wanted, *(where or {})):
            if not isinstance(column, str) or not COLUMN.fullmatch(column):
                raise GovernedError("invalid_request", "column")
            if spec.columns and column not in spec.columns:
                raise GovernedError("source_refused", "column")
        order = tuple((o.lstrip("-"), o.startswith("-")) for o in order_by)
        for column, _ in order:
            if not COLUMN.fullmatch(column) or (
                spec.columns and column not in spec.columns
            ):
                raise GovernedError("source_refused", "column")
        filters = _mapping(where or {}, spec, True)
        return await self._owner.run(
            spec, False, Select(spec.table, wanted, filters, order, limit)
        )

    async def insert(self, values: Mapping[str, object]) -> Result:
        self._writable()
        return await self._owner.run(
            self.spec, True, Insert(self.spec.table, _mapping(values, self.spec, False))
        )

    async def update(
        self, values: Mapping[str, object], *, where: Mapping[str, object]
    ) -> Result:
        """Update rows matching `where`; an empty `where` is refused."""
        self._writable()
        filters = _mapping(where, self.spec, False)
        changes = _mapping(values, self.spec, False)
        return await self._owner.run(
            self.spec, True, Update(self.spec.table, changes, filters)
        )

    async def delete(self, *, where: Mapping[str, object]) -> Result:
        """Delete rows matching `where`; an empty `where` is refused."""
        self._writable()
        filters = _mapping(where, self.spec, False)
        return await self._owner.run(self.spec, True, Delete(self.spec.table, filters))

    def _writable(self) -> None:
        if self.spec.access != "write":
            raise GovernedError("source_refused", self.spec.id)


class Catalog:
    def __init__(
        self,
        sources: Sequence[SourceSpec],
        executor: Executor,
        credentials: Credentials,
        actor: Actor,
        authority: Authority | None = None,
    ) -> None:
        self._sources = {s.id: s for s in sources}
        self._executor, self._credentials = executor, credentials
        self._actor, self._authority = actor, authority

    def source(self, id: str) -> Source:
        spec = self._sources.get(id)
        if spec is None:
            raise GovernedError("unknown_source", id)
        return Source(self, spec)

    async def run(self, spec: SourceSpec, write: bool, operation: Operation) -> Result:
        name = f"governed:{'write' if write else 'read'}:{spec.id}"

        async def call() -> Result:
            # Rule 1: only a person's own credential is used, never a service identity.
            if self._actor.kind != "person":
                raise GovernedError("permission_denied", spec.id)
            credential = await self._credentials.credential(self._actor)
            if credential is None:
                raise GovernedError("permission_denied", spec.id)
            try:
                if callable(getattr(self._executor, "choose", None)):
                    return await cast(Any, self._executor).execute(
                        credential, operation, person=self._actor.subject
                    )
                return await self._executor.execute(credential, operation)
            except GovernedError:
                raise
            except Exception:
                raise GovernedError("unavailable", spec.id) from None

        return await self._run(name, write, call)

    async def choose_warehouse(self, warehouse: str) -> None:
        """Keep `warehouse` for this person. The choice grants nothing."""

        async def call() -> None:
            if self._actor.kind != "person":
                raise GovernedError("permission_denied", "warehouse")
            if await self._credentials.credential(self._actor) is None:
                raise GovernedError("permission_denied", "warehouse")
            choose = getattr(self._executor, "choose", None)
            if not callable(choose):
                raise GovernedError(
                    "capability_unavailable",
                    "this host keeps one warehouse and does not store a choice",
                )
            await choose(self._actor.subject, warehouse)

        await self._run("governed:choose:warehouse", True, call)

    async def warehouses(self) -> tuple[tuple[str, ...], str | None]:
        """The offered warehouse ids and this person's stored choice.

        The stored id is returned when it is no longer offered, so a picker can
        recover. No statement is sent. An executor that does not keep a choice
        returns an empty offer and no choice.
        """

        async def call() -> tuple[tuple[str, ...], str | None]:
            if self._actor.kind != "person":
                raise GovernedError("permission_denied", "warehouse")
            read = getattr(self._executor, "warehouse_choice", None)
            if not callable(read):
                return (), None
            found = await read(self._actor.subject)
            return cast(tuple[tuple[str, ...], str | None], found)

        return await self._run("governed:warehouses", False, call)

    async def _run(
        self, name: str, mutation: bool, call: Callable[[], Awaitable[T]]
    ) -> T:
        outcome = "ok"
        try:
            if self._authority is not None:
                await self._authority.check(name)
            return await call()
        except GovernedError as error:
            outcome = error.code
            raise
        finally:
            if self._authority is not None:
                await self._authority.observe(name, outcome, mutation)


class CatalogContext(Protocol):
    def catalog(self) -> Catalog: ...


def source(context: CatalogContext, id: str) -> Source:
    return context.catalog().source(id)


def create_catalog(
    sources: Sequence[SourceSpec],
    executor: Executor,
    credentials: Credentials,
    actor: Actor,
    authority: Authority | None = None,
) -> Catalog:
    return Catalog(sources, executor, credentials, actor, authority)
