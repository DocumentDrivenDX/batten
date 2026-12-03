"""Render operations to parameterized SQL. Identifiers are validated, never interpolated raw."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from ._values import (
    COLUMN,
    TABLE,
    Delete,
    GovernedError,
    Insert,
    Operation,
    Scalar,
    Select,
    Update,
)


def _column(name: str, quote: Callable[[str], str]) -> str:
    if COLUMN.fullmatch(name) is None:
        raise GovernedError("source_refused", "column")
    return quote(name)


def _table(name: str, quote: Callable[[str], str]) -> str:
    if TABLE.fullmatch(name) is None:
        raise GovernedError("source_refused", "table")
    return ".".join(quote(part) for part in name.split("."))


def _where(
    where: Mapping[str, Scalar], quote: Callable[[str], str], params: dict[str, Scalar]
) -> str:
    clauses = []
    for column, value in where.items():
        name = _column(column, quote)
        if value is None:
            clauses.append(f"{name} IS NULL")
            continue
        key = f"w{len(params)}"
        params[key] = value
        clauses.append(f"{name} = :{key}")
    return " WHERE " + " AND ".join(clauses) if clauses else ""


def render(
    operation: Operation,
    quote: Callable[[str], str],
    table: Callable[[str], str] | None = None,
) -> tuple[str, dict[str, Scalar]]:
    """`(sql, named parameters)` with `:name` placeholders.

    `table` maps the three-part name to the backend's own name; the default quotes each part.
    """
    name = table or (lambda t: _table(t, quote))
    params: dict[str, Scalar] = {}
    if isinstance(operation, Select):
        cols = ", ".join(_column(c, quote) for c in operation.columns) or "*"
        sql = f"SELECT {cols} FROM {name(operation.table)}"
        sql += _where(operation.where, quote, params)
        if operation.order_by:
            order = ", ".join(
                f"{_column(c, quote)} {'DESC' if desc else 'ASC'}"
                for c, desc in operation.order_by
            )
            sql += f" ORDER BY {order}"
        return f"{sql} LIMIT {int(operation.limit)}", params
    if isinstance(operation, Insert):
        names = [_column(c, quote) for c in operation.values]
        for index, value in enumerate(operation.values.values()):
            params[f"v{index}"] = value
        marks = ", ".join(f":v{i}" for i in range(len(names)))
        return (
            f"INSERT INTO {name(operation.table)} ({', '.join(names)}) VALUES ({marks})",
            params,
        )
    if isinstance(operation, Update):
        sets = []
        for index, (column, value) in enumerate(operation.values.items()):
            params[f"v{index}"] = value
            sets.append(f"{_column(column, quote)} = :v{index}")
        sql = f"UPDATE {name(operation.table)} SET {', '.join(sets)}"
        return sql + _where(operation.where, quote, params), params
    assert isinstance(operation, Delete)
    sql = f"DELETE FROM {name(operation.table)}"
    return sql + _where(operation.where, quote, params), params
