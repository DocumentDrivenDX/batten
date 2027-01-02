import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, LiteralString, Never, cast

import psycopg
from pgserver import get_server
from psycopg import sql

from ._storage_rules import Column, Constraint, Table, catalog, schema_permissions
from .provision import GUARD_ROLES, create_guard_roles


def _refuse(table: str, field: str, reason: str) -> Never:
    name = f"{table}.{field}" if field else table
    raise ValueError(f"cannot readmit {name}: {reason}")


def _new_fields(table: str, old: Table, new: Table) -> dict[str, Column]:
    for field, previous in old.columns.items():
        column = new.columns.get(field)
        if column is None:
            _refuse(table, field, "field was removed or renamed")
        if column != previous:
            _refuse(table, field, "field type, default or rule changed")
    if old.rules != new.rules or old.grants != new.grants:
        _refuse(table, "", "table access or index rules changed")
    additions = {
        name: col for name, col in new.columns.items() if name not in old.columns
    }
    for field, column in additions.items():
        _check_column(table, field, column)
    return additions


_IDENTIFIER = r'(?:"(?:[^"]|"")+"|[a-z_][a-z_0-9]*)'
_SCHEMA = r'(?:"app_data"|app_data)'
_TABLE = rf"{_SCHEMA}\.{_IDENTIFIER}"
_TEXT = r"""(?:[Ee]'(?:\\[\s\S]|''|[^'\\])*'|'(?:''|[^'])*'|NULL)"""
_INSTALL = re.compile(
    rf"CREATE TABLE {_TABLE}\s*\("
    rf"|CREATE (?:UNIQUE )?INDEX {_IDENTIFIER} ON {_TABLE}\s"
    rf"|CREATE POLICY {_IDENTIFIER} ON {_TABLE}\s"
    rf"|ALTER TABLE {_TABLE} (?:ADD CONSTRAINT |(?:ENABLE|FORCE) ROW LEVEL SECURITY\s*$)"
    rf"|(?:GRANT|REVOKE) [^;]+? ON (?:SCHEMA {_SCHEMA}|(?:TABLE )?{_TABLE}) (?:TO|FROM) "
    rf"|COMMENT ON (?:TABLE {_TABLE}|COLUMN {_TABLE}\.{_IDENTIFIER}) IS {_TEXT}\Z",
    re.IGNORECASE,
)
_TARGET = re.compile(
    rf"(?:CREATE TABLE|CREATE (?:UNIQUE )?INDEX {_IDENTIFIER} ON|CREATE POLICY {_IDENTIFIER} ON"
    rf"|ALTER TABLE|(?:GRANT|REVOKE) [^;]+? ON(?: TABLE)?|COMMENT ON (?:TABLE|COLUMN))"
    rf" {_SCHEMA}\.({_IDENTIFIER})",
    re.IGNORECASE,
)


def _table_of(statement: str) -> str | None:
    found = _TARGET.match(statement.strip())
    if found is None:
        return None
    name = found[1]
    return name[1:-1].replace('""', '"') if name.startswith('"') else name.lower()


def _install_statement(statement: str) -> bool:
    text = statement.strip().removesuffix(";").rstrip()
    if not _INSTALL.match(text):
        return False
    if text.upper().startswith("CREATE TABLE"):
        quoted = r"""[Ee]'(?:\\.|''|[^'\\])*'|'(?:''|[^'])*'|"(?:""|[^"])*["]"""
        unquoted = re.sub(quoted, "", text, flags=re.DOTALL)
        return unquoted.endswith(")") and not re.search(
            r"\b(?:LIKE|INHERITS|PARTITION)\b|\)\s+AS\b", unquoted, re.I
        )
    return True


def _candidate(
    ddl: Sequence[str], grant: Callable[[psycopg.Connection[Any]], None]
) -> tuple[dict[str, Table], list[Any]]:
    for number, statement in enumerate(ddl, 1):
        if not _install_statement(statement):
            raise ValueError(f"unsupported PostgreSQL install statement {number}")
    with TemporaryDirectory(prefix="batten-readmit-") as directory:
        with get_server(Path(directory) / "pgdata") as server:
            with psycopg.connect(server.get_uri()) as db:
                create_guard_roles(db, adopt=False)
                db.execute("CREATE SCHEMA app_data AUTHORIZATION batten_guard_owner")
                db.execute("SET LOCAL ROLE batten_guard_owner")
                db.execute("SET LOCAL search_path = pg_catalog")
                db.execute("SET LOCAL statement_timeout = '5s'")
                for number, statement in enumerate(ddl, 1):
                    try:
                        db.execute(cast(LiteralString, statement), prepare=True)
                    except psycopg.Error:
                        raise ValueError(
                            f"unsupported PostgreSQL install statement {number}"
                        ) from None
                grant(db)
                db.execute("RESET ROLE")
                tables = catalog(db)
                for table in tables:
                    if db.execute(
                        sql.SQL("SELECT 1 FROM {} LIMIT 1").format(_relation(table))
                    ).fetchone():
                        _refuse(table, "", "install statement populated a table")
                return tables, schema_permissions(db)


def _check_column(table: str, field: str, column: Column) -> None:
    if column.required and column.default is None:
        _refuse(table, field, "new required field has no default")
    if any(column.special):
        _refuse(table, field, "new field uses an unsupported storage rule")
    literal = (
        r"(?:E?'(?:[^']|'')*'|[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false)"
    )
    suffix = (
        rf"(?:::{re.escape(column.type)})?(?: COLLATE {re.escape(column.collation)})?"
    )
    default = column.default
    if default is not None and default.startswith("(") and default.endswith(")"):
        default = default[1:-1]
    if default is not None and not re.fullmatch(literal + suffix, default, re.DOTALL):
        _refuse(table, field, "new field default must be a literal")


_VALUE = r"\(?('(?:[^']|'')*'|[+-]?[0-9]+(?:\.[0-9]+)?)((?:::[a-z0-9 ]+)?(?: COLLATE [^,()\[\]]+)?)\)?"
_ONE = re.compile(rf"CHECK \(\(({_IDENTIFIER}) = {_VALUE}\)\)")
_ANY = re.compile(rf"CHECK \(\(({_IDENTIFIER}) = ANY \(ARRAY\[(.*)\]\)\)\)", re.DOTALL)
_ITEM = re.compile(rf"{_VALUE}(?:, |\Z)")


def _allowed(rule: Constraint) -> tuple[str, str, set[str]] | None:
    """The field, the values' type and the values of a check that only lists what a field may be."""
    if rule.kind != "c":
        return None
    if one := _ONE.fullmatch(rule.definition):
        return one[1], one[3], {one[2]}
    listed = _ANY.fullmatch(rule.definition)
    if listed is None:
        return None
    values: set[str] = set()
    types: set[str] = set()
    at = 0
    while at < len(listed[2]):
        item = _ITEM.match(listed[2], at)
        if item is None:
            return None
        values.add(item[1])
        types.add(item[2])
        at = item.end()
    return (listed[1], types.pop(), values) if len(types) == 1 else None


def _widens(prior: Constraint, target: Constraint) -> bool:
    before, after = _allowed(prior), _allowed(target)
    return (
        before is not None
        and after is not None
        and before[:2] == after[:2]
        and before[2] < after[2]
    )


def _constraint_changes(
    table: str, old: Table, new: Table, added: Iterable[str]
) -> tuple[list[sql.Composed], set[str]]:
    statements: list[sql.Composed] = []
    targets: set[str] = set()
    fields = set(added)
    for name in sorted(old.constraints.keys() | new.constraints.keys()):
        prior, target = old.constraints.get(name), new.constraints.get(name)
        if prior == target:
            continue
        rule = prior or target
        assert rule is not None
        only_new = bool(rule.fields) and fields.issuperset(rule.fields)
        if target is None or not (
            _widens(prior, target)
            if prior is not None
            else target.kind in {"c", "f"} and only_new
        ):
            _refuse(table, ", ".join(rule.fields), "key or constraint changed")
        if prior is not None:
            statements.append(
                sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                    _relation(table), sql.Identifier(name)
                )
            )
        statements.append(
            sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(
                _relation(table),
                sql.Identifier(name),
                sql.SQL(cast(LiteralString, target.definition)),
            )
        )
        if target.target is not None:
            targets.add(target.target)
    return statements, targets


def _relation(table: str) -> sql.Identifier:
    return sql.Identifier("app_data", table)


def _grants(
    table: str, grants: Sequence[tuple[str, str | None, bool]], field: str = ""
) -> list[sql.Composed]:
    statements: list[sql.Composed] = []
    for privilege, grantee, grantable in grants:
        if (
            grantee not in GUARD_ROLES
            or grantable
            or privilege
            not in {
                "SELECT",
                "INSERT",
                "UPDATE",
                "DELETE",
                "REFERENCES",
            }
        ):
            _refuse(table, field, "unsupported new grant")
        assert grantee is not None
        statements.append(
            sql.SQL("GRANT {}{} ON {} TO {}").format(
                sql.SQL(cast(LiteralString, privilege)),
                sql.SQL(" ({})").format(sql.Identifier(field))
                if field
                else sql.SQL(""),
                _relation(table),
                sql.Identifier(grantee),
            )
        )
    return statements


@dataclass
class Plan:
    statements: list[sql.Composed]
    additions: dict[str, list[str]]
    created: list[str]
    touched: set[str]
    """The existing tables that are altered, or that a new link points at."""


def _plan(old: dict[str, Table], new: dict[str, Table], ddl: Sequence[str]) -> Plan:
    columns: list[sql.Composed] = []
    constraints: list[sql.Composed] = []
    additions: dict[str, list[str]] = {}
    touched: set[str] = set()
    for table, previous in old.items():
        if table not in new:
            _refuse(table, "", "table was removed or renamed")
        fields = _new_fields(table, previous, new[table])
        changes, targets = _constraint_changes(table, previous, new[table], fields)
        constraints.extend(changes)
        touched |= targets
        if fields or changes:
            touched.add(table)
        if fields:
            additions[table] = list(fields)
        for field, column in fields.items():
            columns.append(
                sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(
                    _relation(table),
                    sql.Identifier(field),
                    column.definition(),
                )
            )
            columns.extend(_grants(table, column.grants, field))
    created = [table for table in new if table not in old]
    # In the plan's order over all new tables, which may link to each other.
    tables = [
        sql.Composed([sql.SQL(cast(LiteralString, statement))])
        for statement in ddl
        if _table_of(statement) in created
    ]
    for table in created:
        tables.extend(_grants(table, new[table].grants))
        touched |= {
            rule.target for rule in new[table].constraints.values() if rule.target
        }
    return Plan(
        [*columns, *tables, *constraints], additions, created, touched & old.keys()
    )


def _rows(db: psycopg.Connection[Any], table: str, fields: list[str]) -> list[Any]:
    rows = db.execute(
        sql.SQL(
            "SELECT sha256(convert_to((to_jsonb(t) - %s::text[])::text, 'UTF8')), xmin::text "
            "FROM {} t ORDER BY 1, 2 LIMIT 1001"
        ).format(_relation(table)),
        (fields,),
    ).fetchall()
    if len(rows) > 1000:
        _refuse(table, "", "local worker table limit exceeded")
    return rows


def _apply(db: psycopg.Connection[Any], plan: Plan) -> None:
    owners: dict[str, str] = {}
    lent: list[LiteralString] = []
    privileges: tuple[LiteralString, ...] = (
        ("USAGE", "CREATE") if plan.created else ("USAGE",)
    )
    for privilege in privileges:
        if db.execute(
            "SELECT has_schema_privilege('batten_guard_owner', 'app_data', %s)",
            (privilege,),
        ).fetchone() == (False,):
            lent.append(privilege)
            db.execute(
                sql.SQL("GRANT {} ON SCHEMA app_data TO batten_guard_owner").format(
                    sql.SQL(privilege)
                )
            )
    for table in sorted(plan.touched):
        row = db.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = %s::regclass",
            (_relation(table).as_string(db),),
        ).fetchone()
        assert row is not None
        owners[table] = row[0]
        _own(db, table, "batten_guard_owner")
    if plan.created:
        # As on --init: PostgreSQL checks links as the tables' owner, who must reach the schema.
        row = db.execute(
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'app_data'"
        ).fetchone()
        assert row is not None
        owners.update(dict.fromkeys(plan.created, row[0]))
    db.execute("SET LOCAL ROLE batten_guard_owner")
    for statement in plan.statements:
        try:
            db.execute(statement, prepare=True)
        except psycopg.errors.IntegrityError as error:
            _refuse(
                error.diag.table_name or "app_data",
                "",
                "existing rows do not pass a new rule",
            )
    db.execute("RESET ROLE")
    for table, owner in owners.items():
        _own(db, table, owner)
    for privilege in lent:
        db.execute(
            sql.SQL("REVOKE {} ON SCHEMA app_data FROM batten_guard_owner").format(
                sql.SQL(privilege)
            )
        )


def _own(db: psycopg.Connection[Any], table: str, owner: str) -> None:
    db.execute(
        sql.SQL("ALTER TABLE {} OWNER TO {}").format(
            _relation(table), sql.Identifier(owner)
        )
    )


def apply_additions(
    db: psycopg.Connection[Any],
    ddl: Sequence[str],
    grant: Callable[[psycopg.Connection[Any]], None],
    show: Callable[[list[str]], None],
) -> None:
    new, acl = _candidate(ddl, grant)
    db.execute("SET LOCAL search_path = pg_catalog")
    old = catalog(db)
    if schema_permissions(db) != acl:
        raise ValueError("cannot readmit app_data: schema access rules changed")
    plan = _plan(old, new, ddl)
    show([statement.as_string(db) for statement in plan.statements])
    if not plan.statements:
        return
    before = {table: _rows(db, table, []) for table in old}
    create_guard_roles(db, adopt=True)
    _apply(db, plan)
    for table, rows in before.items():
        if rows != _rows(db, table, plan.additions.get(table, [])):
            _refuse(table, "", "existing rows changed during re-admission")
    actual = catalog(db)
    for table in actual.keys() | new.keys():
        if actual.get(table) != new.get(table):
            _refuse(table, "", "storage rules differ after applying the additions")
