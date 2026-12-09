"""Insert or update one row for a prepared effect."""

from __future__ import annotations

from typing import Any, cast

import psycopg
from psycopg import sql


def write_row(
    connection: psycopg.Connection[Any],
    record: dict[str, Any],
    table: sql.Identifier,
    key: sql.Identifier,
    effect: dict[str, Any],
) -> psycopg.Cursor[Any]:
    fields = cast(dict[str, Any], effect["values"])
    if not fields or not fields.keys() <= set(record["fields"]):
        raise ValueError("unexpected prepared effect fields")
    if effect["kind"] == "insert":
        statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            table,
            sql.SQL(", ").join(map(sql.Identifier, fields)),
            sql.SQL(", ").join(sql.Placeholder() for _ in fields),
        )
        return connection.execute(statement, tuple(fields.values()))
    if effect["kind"] != "update" or record["key"] in fields:
        raise ValueError("unsupported prepared effect")
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(field)) for field in fields
    )
    statement = sql.SQL("UPDATE {} SET {} WHERE {} = %s").format(
        table, assignments, key
    )
    return connection.execute(statement, (*fields.values(), effect["key"]))
