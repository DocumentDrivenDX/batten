"""Databricks SQL as the platform: statements run with the signed-in person's own token.

This module imports no SDK. The host supplies `api_for(credential)`, which returns a
`WorkspaceClient(token=...).statement_execution` for that person, and `parameter`, which
builds an SDK `StatementParameterListItem`. Platform grants decide what each person sees.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import cast

from batten.governed import (
    GovernedError,
    Operation,
    Result,
    Scalar,
    Select,
    render,
)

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


class DatabricksSql:
    def __init__(
        self,
        api_for: Callable[[str], object],
        warehouse_id: str,
        parameter: Callable[[str, Scalar], object],
        wait_timeout: str = "30s",
    ) -> None:
        self._api_for, self._warehouse = api_for, warehouse_id
        self._parameter, self._wait = parameter, wait_timeout

    def _call(self, credential: str, operation: Operation) -> Result:
        sql, params = render(operation, _quote)
        api = self._api_for(credential)
        response = getattr(api, "execute_statement")(
            statement=sql,
            warehouse_id=self._warehouse,
            parameters=[self._parameter(n, v) for n, v in params.items()] or None,
            wait_timeout=self._wait,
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
        if not isinstance(operation, Select):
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
        return Result("databricks", served, names, typed)

    async def execute(self, credential: str, operation: Operation) -> Result:
        return await asyncio.to_thread(self._call, credential, operation)
