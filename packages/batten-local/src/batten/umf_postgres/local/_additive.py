"""Plan forward-only additions against PostgreSQL's interpretation of reviewed DDL."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, LiteralString, Never, cast

import psycopg
from pgserver import get_server
from psycopg import sql

from .provision import GUARD_ROLES, create_guard_roles


@dataclass(frozen=True)
class Column:
    type: str
    collation: str
    required: bool
    default: str | None
    special: tuple[str, str, bool]
    grants: list[tuple[str, str | None, bool]]

    def definition(self) -> sql.Composed:
        return sql.SQL("{}{}{}{}").format(
            sql.SQL(cast(LiteralString, self.type)),
            sql.SQL(" COLLATE ") + sql.SQL(cast(LiteralString, self.collation))
            if self.collation
            else sql.SQL(""),
            sql.SQL(" DEFAULT ") + sql.SQL(cast(LiteralString, self.default))
            if self.default is not None
            else sql.SQL(""),
            sql.SQL(" NOT NULL" if self.required else ""),
        )


@dataclass(frozen=True)
class Constraint:
    kind: str
    fields: tuple[str, ...]
    definition: str


@dataclass(frozen=True)
class Table:
    columns: dict[str, Column]
    constraints: dict[str, Constraint]
    rules: tuple[Any, ...]
    grants: list[tuple[str, str, bool]]


def _catalog(db: psycopg.Connection[Any]) -> dict[str, Table]:
    # Both catalogs are read under the same schema name and search path so deparsed
    # expressions, including foreign-key references, are directly comparable.
    tables = {
        name: Table({}, {}, tuple(rules), grants)
        for name, grants, *rules in db.execute("""
            SELECT c.relname, COALESCE((SELECT jsonb_agg(jsonb_build_array(
                     acl.privilege_type, pg_get_userbyid(acl.grantee), acl.is_grantable
                   ) ORDER BY acl.privilege_type, pg_get_userbyid(acl.grantee), acl.is_grantable)
                   FROM aclexplode(c.relacl) acl WHERE acl.grantee <> c.relowner), '[]'::jsonb),
                   c.relkind, c.relrowsecurity, c.relforcerowsecurity,
                   EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhrelid = c.oid),
                   ARRAY(SELECT pg_get_triggerdef(t.oid) || t.tgenabled::text FROM pg_trigger t
                         WHERE t.tgrelid = c.oid AND NOT t.tgisinternal ORDER BY t.tgname),
                   ARRAY(SELECT pg_get_indexdef(i.indexrelid) FROM pg_index i
                         JOIN pg_class idx ON idx.oid = i.indexrelid
                         WHERE i.indrelid = c.oid AND NOT EXISTS (
                             SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid
                               AND k.conrelid = c.oid
                         ) ORDER BY idx.relname),
                   ARRAY(SELECT row(p.polname, p.polcmd, p.polpermissive, ARRAY(
                                      SELECT pg_get_userbyid(role) FROM unnest(p.polroles) role
                                      ORDER BY pg_get_userbyid(role)
                                    ),
                                    pg_get_expr(p.polqual, p.polrelid),
                                    pg_get_expr(p.polwithcheck, p.polrelid))::text
                         FROM pg_policy p WHERE p.polrelid = c.oid ORDER BY p.polname)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app_data' AND c.relkind NOT IN ('i', 'I', 'S')
            ORDER BY c.relname
        """)
    }
    for (
        table,
        field,
        kind,
        collation,
        required,
        default,
        generated,
        identity,
        custom_type,
        grants,
    ) in db.execute("""
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
               CASE WHEN a.attcollation = 0 THEN '' ELSE a.attcollation::regcollation::text END,
               a.attnotnull, pg_get_expr(d.adbin, d.adrelid),
               a.attgenerated, a.attidentity, typ.typnamespace <> 'pg_catalog'::regnamespace,
               COALESCE((SELECT jsonb_agg(jsonb_build_array(
                   acl.privilege_type, role.rolname, acl.is_grantable
               ) ORDER BY acl.privilege_type, role.rolname, acl.is_grantable)
               FROM aclexplode(a.attacl) acl LEFT JOIN pg_roles role ON role.oid = acl.grantee),
               '[]'::jsonb)
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_type typ ON typ.oid = a.atttypid
        LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
        WHERE c.relnamespace = 'app_data'::regnamespace AND c.relkind = 'r'
          AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY c.relname, a.attnum
    """):
        tables[table].columns[field] = Column(
            kind,
            collation,
            required,
            default,
            (generated, identity, custom_type),
            grants,
        )
    for table, name, kind, fields, definition in db.execute("""
        SELECT c.relname, k.conname, k.contype,
               ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS f(num, ord)
                     JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = f.num
                     ORDER BY f.ord),
               pg_get_constraintdef(k.oid)
        FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
        WHERE c.relnamespace = 'app_data'::regnamespace AND k.contype <> 'n'
        ORDER BY c.relname, k.conname
    """):
        tables[table].constraints[name] = Constraint(kind, tuple(fields), definition)
    return tables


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
        _check_column(table, field, column, existing=True)
    return additions


# Replay only forms used by the install compiler, in a separate cluster with no
# application data. Extended protocol rejects multiple statements in one entry.
_IDENTIFIER = r'(?:"(?:[^"]|"")+"|[a-z_][a-z_0-9]*)'
_SCHEMA = r'(?:"app_data"|app_data)'
_TABLE = rf"{_SCHEMA}\.{_IDENTIFIER}"
_INSTALL = re.compile(
    rf"CREATE TABLE {_TABLE}\s*\("
    rf"|CREATE (?:UNIQUE )?INDEX {_IDENTIFIER} ON {_TABLE}\s"
    rf"|CREATE POLICY {_IDENTIFIER} ON {_TABLE}\s"
    rf"|ALTER TABLE {_TABLE} (?:ADD CONSTRAINT |(?:ENABLE|FORCE) ROW LEVEL SECURITY\s*$)"
    rf"|(?:GRANT|REVOKE) [^;]+? ON (?:SCHEMA {_SCHEMA}|(?:TABLE )?{_TABLE}) (?:TO|FROM) ",
    re.IGNORECASE,
)


def _install_statement(statement: str) -> bool:
    text = statement.strip().removesuffix(";").rstrip()
    if not _INSTALL.match(text):
        return False
    if text.upper().startswith("CREATE TABLE"):
        # The plan describes table definitions, rather than SELECT/LIKE copies.
        # Quoted names and literal values are not SQL keywords.
        quoted = r"""[Ee]'(?:\\.|''|[^'\\])*'|'(?:''|[^'])*'|"(?:""|[^"])*["]"""
        unquoted = re.sub(quoted, "", text, flags=re.DOTALL)
        return unquoted.endswith(")") and not re.search(
            r"\b(?:LIKE|INHERITS|PARTITION)\b|\)\s+AS\b", unquoted, re.I
        )
    return True


def _schema_permissions(db: psycopg.Connection[Any]) -> list[Any]:
    return list(
        db.execute("""
        SELECT pg_get_userbyid(acl.grantee), acl.privilege_type, acl.is_grantable
        FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) acl
        WHERE n.nspname = 'app_data' AND acl.grantee <> n.nspowner
        ORDER BY 1, 2, 3
    """)
    )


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
                tables = _catalog(db)
                for table in tables:
                    if db.execute(
                        sql.SQL("SELECT 1 FROM {} LIMIT 1").format(_relation(table))
                    ).fetchone():
                        _refuse(table, "", "install statement populated a table")
                return tables, _schema_permissions(db)


def _check_column(table: str, field: str, column: Column, *, existing: bool) -> None:
    if existing and column.required and column.default is None:
        _refuse(table, field, "new required field has no default")
    if any(column.special):
        _refuse(table, field, "new field uses an unsupported storage rule")
    # PostgreSQL deparses literals with the column's type and collation. Do not
    # copy expressions that can call a function or refer to a database object.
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


def _check_constraints(table: str, old: Table, new: Table) -> None:
    for name in old.constraints.keys() | new.constraints.keys():
        prior, target = old.constraints.get(name), new.constraints.get(name)
        if prior != target:
            rule = prior or target
            assert rule is not None
            _refuse(table, ", ".join(rule.fields), "key or constraint changed")


def _relation(table: str) -> sql.Identifier:
    return sql.Identifier("app_data", table)


def _constraint(name: str, rule: Constraint) -> sql.Composed:
    return sql.SQL("CONSTRAINT {} {}").format(
        sql.Identifier(name), sql.SQL(cast(LiteralString, rule.definition))
    )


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


def _new_table(table: str, target: Table) -> list[sql.Composed]:
    if target.rules != ("r", False, False, False, [], [], []):
        _refuse(table, "", "unsupported new table storage or access rules")
    columns: list[sql.Composed] = []
    grants = _grants(table, target.grants)
    for field, column in target.columns.items():
        _check_column(table, field, column, existing=False)
        columns.append(
            sql.SQL("{} {}").format(sql.Identifier(field), column.definition())
        )
        grants.extend(_grants(table, column.grants, field))
    for name, rule in target.constraints.items():
        if rule.kind not in {"p", "u"}:
            _refuse(table, ", ".join(rule.fields), "unsupported new table constraint")
        columns.append(_constraint(name, rule))
    create = sql.SQL("CREATE TABLE {} ({})").format(
        _relation(table), sql.SQL(", ").join(columns)
    )
    return [create, *grants]


def _plan(
    old: dict[str, Table], new: dict[str, Table]
) -> tuple[list[sql.Composed], dict[str, list[str]], bool]:
    statements: list[sql.Composed] = []
    additions: dict[str, list[str]] = {}
    for table, previous in old.items():
        if table not in new:
            _refuse(table, "", "table was removed or renamed")
        fields = _new_fields(table, previous, new[table])
        _check_constraints(table, previous, new[table])
        if fields:
            additions[table] = list(fields)
        for field, column in fields.items():
            statements.append(
                sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(
                    _relation(table),
                    sql.Identifier(field),
                    column.definition(),
                )
            )
            statements.extend(_grants(table, column.grants, field))
    new_tables = new.keys() - old.keys()
    for table in sorted(new_tables):
        statements.extend(_new_table(table, new[table]))
    return statements, additions, bool(new_tables)


def _rows(db: psycopg.Connection[Any], table: str, fields: list[str]) -> list[Any]:
    # Compare the complete old projection, including the physical row version.
    # Retaining only hashes keeps application values out of diagnostics.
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


def _apply(
    db: psycopg.Connection[Any],
    statements: list[sql.Composed],
    additions: dict[str, list[str]],
    creates_tables: bool,
) -> None:
    # Legacy tables belong to the database administrator. Delegate ownership only
    # during this transaction and only for the tables receiving new fields.
    owners = {}
    privileges = ("USAGE", "CREATE") if creates_tables else ("USAGE",)
    temporary = []
    for privilege in privileges:
        if db.execute(
            "SELECT has_schema_privilege('batten_guard_owner', 'app_data', %s)",
            (privilege,),
        ).fetchone() == (False,):
            temporary.append(privilege)
            db.execute(
                sql.SQL("GRANT {} ON SCHEMA app_data TO batten_guard_owner").format(
                    sql.SQL(cast(LiteralString, privilege)),
                )
            )
    for table in additions:
        row = db.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = %s::regclass",
            (_relation(table).as_string(db),),
        ).fetchone()
        assert row is not None
        owners[table] = row[0]
        db.execute(
            sql.SQL("ALTER TABLE {} OWNER TO batten_guard_owner").format(
                _relation(table)
            )
        )
    db.execute("SET LOCAL ROLE batten_guard_owner")
    for statement in statements:
        db.execute(statement)
    db.execute("RESET ROLE")
    for table, owner in owners.items():
        db.execute(
            sql.SQL("ALTER TABLE {} OWNER TO {}").format(
                _relation(table), sql.Identifier(owner)
            )
        )
    for privilege in temporary:
        db.execute(
            sql.SQL("REVOKE {} ON SCHEMA app_data FROM batten_guard_owner").format(
                sql.SQL(cast(LiteralString, privilege)),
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
    old = _catalog(db)
    if _schema_permissions(db) != acl:
        raise ValueError("cannot readmit app_data: schema access rules changed")
    statements, additions, creates_tables = _plan(old, new)
    show([statement.as_string(db) for statement in statements])
    if not statements:
        return
    before = {table: _rows(db, table, []) for table in old}
    create_guard_roles(db, adopt=True)
    _apply(db, statements, additions, creates_tables)
    for table, rows in before.items():
        if rows != _rows(db, table, additions.get(table, [])):
            _refuse(table, "", "existing rows changed during re-admission")
    for table in new.keys() - old.keys():
        if _rows(db, table, []):
            _refuse(table, "", "new table is not empty")
    actual = _catalog(db)
    for table in actual.keys() | new.keys():
        if actual.get(table) != new.get(table):
            _refuse(table, "", "storage rules differ after applying the additions")
