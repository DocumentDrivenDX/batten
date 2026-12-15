"""Databricks SQL as the platform: statements run with the signed-in person's own token.

This module imports no SDK. The host supplies `api_for(credential)`, which returns a
`WorkspaceClient(token=...).statement_execution` for that person, and `parameter`, which
builds an SDK `StatementParameterListItem`. Platform grants decide what each person sees.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import cast

from batten.governed import (
    GovernedError,
    NamedRead,
    Operation,
    Result,
    Scalar,
    Select,
    render,
)
from batten.settings import WAREHOUSE, SettingsError, Store

from ._run import StatementRun, text

__all__ = ["DatabricksSql"]
_INTEGERS = {"BYTE", "SHORT", "INT", "LONG"}
_FLOATS = {"FLOAT", "DOUBLE", "DECIMAL"}


def _quote(name: str) -> str:
    return "`" + name + "`"


def _cell(value: object, kind: str) -> Scalar:
    if value is None:
        return None
    text = str(value)
    if kind in _INTEGERS:
        return int(text)
    if kind in _FLOATS:
        return float(text)
    if kind == "BOOLEAN":
        return text.lower() == "true"
    return text


def _bad_warehouse(name: object) -> bool:
    return (
        not isinstance(name, str)
        or not 1 <= len(name) <= 128
        or any(c.isspace() or ord(c) < 32 for c in name)
    )


def _offered(default: str, offered: Sequence[str] | None) -> tuple[str, ...]:
    names = tuple(offered) if offered is not None else (default,)
    if (
        _bad_warehouse(default)
        or not names
        or default not in names
        or len(set(names)) != len(names)
        or any(_bad_warehouse(name) for name in names)
    ):
        raise GovernedError("invalid_request", "warehouse")
    return names


class DatabricksSql:
    def __init__(
        self,
        api_for: Callable[[str], object],
        warehouse_id: str,
        parameter: Callable[[str, Scalar], object],
        wait_timeout: str = "5s",
        *,
        offered: Sequence[str] | None = None,
        choices: Store | None = None,
        timeout_seconds: float = 25.0,
    ) -> None:
        """`timeout_seconds` is the longest one statement may take before it is cancelled. Keep
        it below the host's own time limit for a call, which ends a write with nothing known.
        `wait_timeout` is only how long the first request stays open: the statement API takes
        `0s`, or `5s` to `50s`."""
        if not 0 < timeout_seconds < float("inf"):
            raise GovernedError("invalid_request", "timeout_seconds")
        self._seconds = timeout_seconds
        self._api_for, self._parameter, self._wait = api_for, parameter, wait_timeout
        self._default = warehouse_id
        self._offered = _offered(warehouse_id, offered)
        self._choices = choices

    @property
    def offered(self) -> tuple[str, ...]:
        """Warehouses the operator offers. The constructor's id is the default."""
        return self._offered

    @property
    def choices(self) -> Store | None:
        """The person's settings, or None when this host keeps one warehouse."""
        return self._choices

    def with_choices(self, choices: Store) -> DatabricksSql:
        """The same offer, reading and writing choices in `choices`."""
        return DatabricksSql(
            self._api_for,
            self._default,
            self._parameter,
            self._wait,
            offered=self._offered,
            choices=choices,
            timeout_seconds=self._seconds,
        )

    async def choose(self, person: str, warehouse: str) -> None:
        """Store `warehouse` for `person`. The host passes the session's subject."""
        if self._choices is None:
            raise GovernedError(
                "capability_unavailable",
                "this host keeps one warehouse and does not store a choice",
            )
        if _bad_warehouse(warehouse):
            raise GovernedError("invalid_request", "warehouse")
        if warehouse not in self._offered:
            raise GovernedError(
                "warehouse_refused",
                "choose a warehouse the operator offers",
            )
        try:
            await self._choices.put(person, WAREHOUSE, warehouse)
        except SettingsError as error:
            code = "unavailable" if error.code == "unavailable" else "invalid_request"
            raise GovernedError(code, "warehouse") from None

    async def warehouse_choice(self, person: str) -> tuple[tuple[str, ...], str | None]:
        """The offer, and the stored id even when it is no longer offered."""
        if self._choices is None:
            return self._offered, None
        try:
            found = await self._choices.get(person, WAREHOUSE)
        except SettingsError:
            raise GovernedError("unavailable", "warehouse") from None
        return self._offered, found

    async def _resolve(self, person: str | None) -> str:
        if self._choices is None or not person:
            return self._default
        try:
            found = await self._choices.get(person, WAREHOUSE)
        except SettingsError:
            raise GovernedError("unavailable", "warehouse") from None
        if found is None:
            return self._default
        if found not in self._offered:
            raise GovernedError(
                "warehouse_refused",
                "choose a warehouse the operator offers",
            )
        return found

    async def execute(
        self, credential: str, operation: Operation, *, person: str | None = None
    ) -> Result:
        """Run the operation as the person, within `timeout_seconds`.

        The time limit covers every call to the platform, and a read answered after it is
        refused. A write that is cancelled gets up to three seconds more to say how it ended.

        A statement that could not be sent in time is `unavailable` and is never sent later.
        A write whose ending is not known is `uncertain`: it may have happened, so look at the
        table before you repeat it."""
        warehouse = await self._resolve(person)
        sql, params = render(operation, _quote)
        extra: dict[str, object] = {}
        if isinstance(operation, NamedRead):
            extra["row_limit"] = operation.limit  # reports truncation, unlike LIMIT
        reading = isinstance(operation, (Select, NamedRead))
        run = StatementRun(self._api_for(credential), not reading, self._seconds)
        response = await run.finished(
            statement=sql,
            warehouse_id=warehouse,
            parameters=[self._parameter(n, v) for n, v in params.items()] or None,
            wait_timeout=self._wait,
            **extra,
        )
        served = datetime.now(UTC)
        if not isinstance(operation, (Select, NamedRead)):
            return Result(
                "databricks", served, affected=await self._affected(run, response)
            )
        rows = await run.rows(response, operation.limit)
        return self._read(response, rows, served)

    @staticmethod
    async def _affected(run: StatementRun, response: object) -> int:
        rows = await run.rows(response, 1)
        try:
            return int(str(rows[0][0])) if rows and rows[0] else 0
        except ValueError:
            raise GovernedError("uncertain", "affected") from None

    @staticmethod
    def _read(response: object, rows: list[list[object]], served: datetime) -> Result:
        manifest = getattr(response, "manifest", None)
        columns = list(
            cast(
                Iterable[object],
                getattr(getattr(manifest, "schema", None), "columns", None) or [],
            )
        )
        names = tuple(text(getattr(c, "name", "")) for c in columns)
        kinds = [text(getattr(c, "type_name", "")) for c in columns]
        typed = tuple(
            tuple(_cell(v, kinds[i] if i < len(kinds) else "") for i, v in enumerate(r))
            for r in rows
        )
        truncated = getattr(manifest, "truncated", None) is True
        return Result("databricks", served, names, typed, truncated=truncated)
