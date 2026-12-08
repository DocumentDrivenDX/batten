"""Set-selecting effects (CONTRACT-912, `umf.actions.sets/1`): `set`, `delete` by `where`, `assert`.

The worker supplies a typed predicate and its bounds; the host selects in the action's own
transaction, at the effect's position, so each effect sees the earlier ones. Selection is ordered
by the record key, takes up to `limit + 1` identities (locking them for a mutation) and decides
the guards before any write: an overflow identity is `limit_exceeded`, an unmet `expect` is
`expect_unmet`. `SERIALIZABLE` protects the predicate read against concurrent inserts. Stepping
(`on_limit: step`) is not offered."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import psycopg
from psycopg import sql

MAX_NODES = 64
MAX_DEPTH = 8
MAX_IN = 64
MAX_LIMIT = 1000  # the executor's published ceiling
COMPARE = {
    "eq": sql.SQL("="),
    "ne": sql.SQL("<>"),
    "lt": sql.SQL("<"),
    "lte": sql.SQL("<="),
    "gt": sql.SQL(">"),
    "gte": sql.SQL(">="),
}
_SCALAR = (str, int, float, bool)


class Rejected(Exception):
    """A business rejection of the whole invocation (`limit_exceeded`, `expect_unmet`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def check(effect: Mapping[str, Any], record: Mapping[str, Any]) -> None:
    """Refuse a malformed selector effect before any statement runs."""
    fields = set(record["fields"])
    _node(effect["where"], fields, 1, [0])
    _index_term(effect["where"], record)
    limit = effect["limit"]
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(
            "a set effect needs a positive limit within the executor ceiling"
        )
    if effect.get("on_limit", "reject") != "reject":
        raise ValueError("this executor does not step")
    expect = _expect(effect.get("expect"))
    if effect["kind"] == "assert":
        if expect is None:
            raise ValueError("an assert needs expect")
        needed = expect.get("max", expect.get("min", 0))
        if limit < needed:  # the budget must tell a satisfied maximum from overflow
            raise ValueError("an assert limit must reach its expected bound")
    elif "values" in effect:
        values = effect["values"]
        if (
            not isinstance(values, dict)
            or not values
            or not set(values) <= fields - {record["key"]}
        ):
            raise ValueError("unexpected prepared effect fields")


def _expect(value: object) -> dict[str, int] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not value or not set(value) <= {"min", "max"}:
        raise ValueError("expect needs min, max or both")
    expect = cast(dict[str, int], value)
    if any(type(v) is not int or v < 0 for v in expect.values()):
        raise ValueError("expect bounds are nonnegative integers")
    if "min" in expect and "max" in expect and expect["min"] > expect["max"]:
        raise ValueError("expect min exceeds max")
    return expect


def _node(node: object, fields: set[str], depth: int, seen: list[int]) -> None:
    seen[0] += 1
    if depth > MAX_DEPTH or seen[0] > MAX_NODES:
        raise ValueError("where is too large")
    if not isinstance(node, dict) or len(node) != 1:
        raise ValueError("where is not a predicate")
    ((op, args),) = node.items()
    if op in {"and", "or"}:
        if not isinstance(args, list) or not args:
            raise ValueError("and and or need operands")
        for child in args:
            _node(child, fields, depth + 1, seen)
    elif op == "not":
        _node(args, fields, depth + 1, seen)
    elif op in COMPARE or op == "in":
        _comparison(op, args, fields)
    else:
        raise ValueError("unsupported where operator")


def _comparison(op: str, args: object, fields: set[str]) -> None:
    if not isinstance(args, list) or len(args) != 2 or args[0] not in fields:
        raise ValueError("a comparison names a declared field and one value")
    operand = args[1]
    if op == "in":
        ok = (
            isinstance(operand, list)
            and 1 <= len(operand) <= MAX_IN
            and all(isinstance(v, _SCALAR) for v in operand)
        )
    else:
        ok = isinstance(operand, _SCALAR)
    if not ok:
        raise ValueError("a comparison value is not a bounded scalar")


def _index_term(where: Mapping[str, Any], record: Mapping[str, Any]) -> None:
    """An `eq` or `in` on the key or an indexed field, whole or as a top-level conjunct."""
    indexed = {record["key"], *record.get("indexed", [])}
    ((op, args),) = where.items()
    terms = args if op == "and" else [where]
    for term in terms:
        ((name, operands),) = term.items()
        if name in {"eq", "in"} and operands[0] in indexed:
            return
    raise ValueError("where has no index-usable access term")


def _predicate(node: Mapping[str, Any]) -> tuple[sql.Composable, list[Any]]:
    ((op, args),) = node.items()
    if op in {"and", "or"}:
        parts = [_predicate(child) for child in args]
        glue = sql.SQL(" AND ") if op == "and" else sql.SQL(" OR ")
        joined = glue.join(p for p, _ in parts)
        return sql.SQL("({})").format(joined), [v for _, vs in parts for v in vs]
    if op == "not":
        inner, values = _predicate(args)
        return sql.SQL("NOT ({})").format(inner), values
    field = sql.Identifier(args[0])
    if op == "in":
        return sql.SQL("{} = ANY(%s)").format(field), [list(args[1])]
    return sql.SQL("{} {} %s").format(field, COMPARE[op]), [args[1]]


def _select(
    connection: psycopg.Connection[Any],
    record: Mapping[str, Any],
    effect: Mapping[str, Any],
    *,
    lock: bool,
) -> list[Any]:
    """Up to `limit + 1` identities in key order, locked when the effect writes."""
    where, params = _predicate(effect["where"])
    statement = sql.SQL(
        "SELECT {key} FROM {table} WHERE {where} ORDER BY {key} LIMIT %s{lock}"
    ).format(
        key=sql.Identifier(record["key"]),
        table=sql.Identifier("app_data", record["id"]),
        where=where,
        lock=sql.SQL(" FOR UPDATE" if lock else ""),
    )
    return [
        row[0] for row in connection.execute(statement, (*params, effect["limit"] + 1))
    ]


def _decide(count: int, effect: Mapping[str, Any]) -> None:
    if count > effect["limit"]:
        raise Rejected("limit_exceeded")
    expect = effect.get("expect") or {}
    if count < expect.get("min", 0) or count > expect.get("max", count):
        raise Rejected("expect_unmet")


def run(
    connection: psycopg.Connection[Any],
    record: Mapping[str, Any],
    effect: Mapping[str, Any],
) -> int:
    """Run one selector effect at its position; returns the identities it selected."""
    mutates = effect["kind"] != "assert"
    chosen = _select(connection, record, effect, lock=mutates)
    _decide(len(chosen), effect)
    if mutates and chosen:
        table, key = (
            sql.Identifier("app_data", record["id"]),
            sql.Identifier(record["key"]),
        )
        if effect["kind"] == "delete":
            connection.execute(
                sql.SQL("DELETE FROM {} WHERE {} = ANY(%s)").format(table, key),
                (chosen,),
            )
        else:
            values = effect["values"]
            assign = sql.SQL(", ").join(
                sql.SQL("{} = %s").format(sql.Identifier(f)) for f in values
            )
            connection.execute(
                sql.SQL("UPDATE {} SET {} WHERE {} = ANY(%s)").format(
                    table, assign, key
                ),
                (*values.values(), chosen),
            )
    return len(chosen)
