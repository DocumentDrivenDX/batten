"""Client for `batten.data.catalog/1` (CONTRACT-017): declared tables, the caller's credential."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar, cast

from batten.contracts import Actor

from ._sql import Operation
from ._statements import MAX_LIMIT, NamedRead, StatementSpec, bind_values
from ._values import (
    COLUMN,
    Delete,
    GovernedError,
    GrantsReport,
    Insert,
    Result,
    Scalar,
    Select,
    SourceSpec,
    TableGrants,
    Update,
)

MAX_VALUES = 64
T = TypeVar("T")


class Executor(Protocol):
    """Runs one operation with the caller's own credential. It caches nothing.

    An executor that keeps a warehouse choice also accepts `person` on `execute`
    and implements `choose`. The catalog passes the signed-in subject only then.
    An executor that can report grants implements
    `grants(credential, tables) -> TableGrants`.
    """

    async def execute(self, credential: str, operation: Operation) -> Result: ...


class Credentials(Protocol):
    """Host binding: the credential this person holds on the platform, or None."""

    async def credential(self, actor: Actor) -> str | None: ...


class Authority(Protocol):
    """Allows and audits each operation.

    An authority backed by live grants also implements
    `granted(operation) -> Mapping | None`: the approved params, which the catalog holds
    a source's columns to, or None when no ledger is bound. It refuses rather than
    answer None when a ledger is bound and the params cannot be read.
    """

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


def _used(operation: Select | Insert | Update | Delete) -> set[str]:
    """Every column an operation names."""
    if isinstance(operation, Select):
        ordered = {column for column, _ in operation.order_by}
        return {*operation.columns, *operation.where, *ordered}
    if isinstance(operation, Insert):
        return set(operation.values)
    if isinstance(operation, Update):
        return {*operation.values, *operation.where}
    return set(operation.where)


def _weakest(levels: Iterable[str]) -> str:
    """A statement reads every source: one `none` stops it, else one unknown hides it."""
    found = set(levels)
    if "none" in found:
        return "none"
    return "unknown" if "unknown" in found else "read"


class Statement:
    """One declared statement. Building it does no I/O."""

    def __init__(self, owner: Catalog, spec: StatementSpec) -> None:
        self._owner, self.spec = owner, spec

    async def run(self, values: Mapping[str, object] | None = None) -> Result:
        """Its rows as the caller, at most the declared limit (`Result.truncated`)."""
        return await self._owner.run_statement(self.spec, values or {})


class Catalog:
    def __init__(
        self,
        sources: Sequence[SourceSpec],
        executor: Executor,
        credentials: Credentials,
        actor: Actor,
        authority: Authority | None = None,
        statements: Sequence[StatementSpec] = (),
    ) -> None:
        self._statements = {s.id: s for s in statements}
        self._sources = {s.id: s for s in sources}
        self._executor, self._credentials = executor, credentials
        self._actor, self._authority = actor, authority

    def source(self, id: str) -> Source:
        spec = self._sources.get(id)
        if spec is None:
            raise GovernedError("unknown_source", id)
        return Source(self, spec)

    def statement(self, id: str) -> Statement:
        spec = self._statements.get(id)
        if spec is None:
            raise GovernedError("unknown_statement", id)
        return Statement(self, spec)

    async def _credential(self, detail: str) -> str:
        """Rule 1: only a person's own credential is used, never a service identity."""
        if self._actor.kind == "person":
            credential = await self._credentials.credential(self._actor)
            if credential is not None:
                return credential
        raise GovernedError("permission_denied", detail)

    async def _execute(self, detail: str, operation: Operation) -> Result:
        credential = await self._credential(detail)
        try:
            if callable(getattr(self._executor, "choose", None)):
                return await cast(Any, self._executor).execute(
                    credential, operation, person=self._actor.subject
                )
            return await self._executor.execute(credential, operation)
        except GovernedError:
            raise
        except Exception:
            raise GovernedError("unavailable", detail) from None

    async def _approved(self, spec: SourceSpec) -> SourceSpec:
        """The source with only the columns its live grant covers. No columns means every
        column only where the declaration and the grant both say so."""
        ask = getattr(self._authority, "granted", None)
        if ask is None:
            return spec
        params = await cast(Any, ask)(f"governed:read:{spec.id}")
        if params is None:
            return spec
        granted = params.get("columns")
        if not isinstance(granted, list):
            raise GovernedError("permission_denied", spec.id)
        if not spec.columns and not granted:
            return spec
        held = tuple(c for c in spec.columns or granted if c in granted)
        if not held:
            raise GovernedError("permission_denied", spec.id)
        return replace(spec, columns=held)

    async def run_statement(
        self, spec: StatementSpec, values: Mapping[str, object]
    ) -> Result:
        """Runs the declared statement of that id, and only if `spec` is that declaration."""
        declared = self._statements.get(spec.id)
        if declared is None:
            raise GovernedError("unknown_statement", spec.id)
        if declared != spec:
            raise GovernedError("invalid_request", "statement")
        bound = bind_values(declared, values)

        async def call() -> Result:
            # Revoking or narrowing a table's grant also holds for statements that read it.
            sources = []
            for id in declared.sources:
                if self._authority is not None:
                    await self._authority.check(f"governed:read:{id}")
                sources.append(await self._approved(self._sources[id]))
            return await self._execute(
                declared.id,
                NamedRead(declared.text, tuple(sources), bound, declared.limit),
            )

        return await self._run(f"governed:statement:{declared.id}", False, call)

    async def grants(self) -> GrantsReport:
        """What the platform says this person may do with each declared source and statement.

        Batten repeats the platform's answer and keeps none of it. What the platform did
        not answer is `unknown`; an executor that cannot report makes everything unknown."""

        async def call() -> GrantsReport:
            credential = await self._credential("grants")
            found = TableGrants("unknown", datetime.now(UTC), {})
            ask = getattr(self._executor, "grants", None)
            if callable(ask):
                tables = tuple(dict.fromkeys(s.table for s in self._sources.values()))
                try:
                    found = cast(TableGrants, await cast(Any, ask)(credential, tables))
                except GovernedError:
                    raise
                except Exception:
                    raise GovernedError("unavailable", "grants") from None
            levels = {
                s.id: level if level in ("none", "read", "write") else "unknown"
                for s in self._sources.values()
                for level in (found.tables.get(s.table),)
            }
            return GrantsReport(
                found.platform,
                found.served_at,
                levels,
                {
                    s.id: _weakest(levels[source] for source in s.sources)
                    for s in self._statements.values()
                },
            )

        return await self._run("governed:grants", False, call)

    async def run(
        self,
        spec: SourceSpec,
        write: bool,
        operation: Select | Insert | Update | Delete,
    ) -> Result:
        if self._sources.get(spec.id) != spec or operation.table != spec.table:
            raise GovernedError("unknown_source", spec.id)
        name = f"governed:{'write' if write else 'read'}:{spec.id}"

        async def call() -> Result:
            held = (await self._approved(spec)).columns
            every = isinstance(operation, Select) and not operation.columns
            if held != spec.columns and (every or not _used(operation) <= set(held)):
                raise GovernedError("source_refused", "column")
            return await self._execute(spec.id, operation)

        return await self._run(name, write, call)

    async def choose_warehouse(self, warehouse: str) -> None:
        """Keep `warehouse` for this person. The choice grants nothing."""

        async def call() -> None:
            await self._credential("warehouse")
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
        outcome = "unavailable"  # what an error that is not a refusal is recorded as
        try:
            if self._authority is not None:
                await self._authority.check(name)
            found = await call()
            outcome = "ok"
            return found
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


def statement(context: CatalogContext, id: str) -> Statement:
    return context.catalog().statement(id)


def create_catalog(
    sources: Sequence[SourceSpec],
    executor: Executor,
    credentials: Credentials,
    actor: Actor,
    authority: Authority | None = None,
    statements: Sequence[StatementSpec] = (),
) -> Catalog:
    return Catalog(sources, executor, credentials, actor, authority, statements)
