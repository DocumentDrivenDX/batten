"""Databricks SQL as the platform: statements run with the signed-in person's own token.

This module imports no SDK. The host supplies `api_for(credential)`, which returns a
`WorkspaceClient(token=...).statement_execution` for that person, and `parameter`, which
builds an SDK `StatementParameterListItem`. Platform grants decide what each person sees.
"""

from __future__ import annotations

import asyncio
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

__all__ = ["DatabricksSql"]
_DENIED = ("PERMISSION_DENIED", "INSUFFICIENT_PERMISSIONS", "UNAUTHORIZED")
_INTEGERS = {"BYTE", "SHORT", "INT", "LONG"}
_FLOATS = {"FLOAT", "DOUBLE", "DECIMAL"}


def _quote(name: str) -> str:
    return "`" + name + "`"


def _text(value: object) -> str:
    return str(getattr(value, "value", value) or "")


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
        wait_timeout: str = "30s",
        *,
        offered: Sequence[str] | None = None,
        choices: Store | None = None,
    ) -> None:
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

    def _call(self, credential: str, operation: Operation, warehouse: str) -> Result:
        sql, params = render(operation, _quote)
        api = self._api_for(credential)
        extra: dict[str, object] = {}
        if isinstance(operation, NamedRead):
            extra["row_limit"] = operation.limit  # reports truncation, unlike LIMIT
        response = getattr(api, "execute_statement")(
            statement=sql,
            warehouse_id=warehouse,
            parameters=[self._parameter(n, v) for n, v in params.items()] or None,
            wait_timeout=self._wait,
            **extra,
        )
        status = getattr(response, "status", None)
        state = _text(getattr(status, "state", ""))
        if state != "SUCCEEDED":
            error = getattr(status, "error", None)
            code = _text(getattr(error, "error_code", "")) + _text(
                getattr(error, "message", "")
            )
            if any(marker in code.upper() for marker in _DENIED):
                raise GovernedError("permission_denied", "platform")
            raise GovernedError("unavailable", state)
        return self._result(response, operation)

    def _result(self, response: object, operation: Operation) -> Result:
        served = datetime.now(UTC)
        result = getattr(response, "result", None)
        data = cast(
            Iterable[Iterable[object]], getattr(result, "data_array", None) or []
        )
        rows = [list(row) for row in data]
        if not isinstance(operation, (Select, NamedRead)):
            affected = int(str(rows[0][0])) if rows and rows[0] else 0
            return Result("databricks", served, affected=affected)
        manifest = getattr(response, "manifest", None)
        columns = list(
            cast(
                Iterable[object],
                getattr(getattr(manifest, "schema", None), "columns", None) or [],
            )
        )
        names = tuple(_text(getattr(c, "name", "")) for c in columns)
        kinds = [_text(getattr(c, "type_name", "")) for c in columns]
        typed = tuple(
            tuple(_cell(v, kinds[i] if i < len(kinds) else "") for i, v in enumerate(r))
            for r in rows
        )
        truncated = getattr(manifest, "truncated", None) is True
        return Result("databricks", served, names, typed, truncated=truncated)

    async def execute(
        self, credential: str, operation: Operation, *, person: str | None = None
    ) -> Result:
        warehouse = await self._resolve(person)
        return await asyncio.to_thread(self._call, credential, operation, warehouse)
