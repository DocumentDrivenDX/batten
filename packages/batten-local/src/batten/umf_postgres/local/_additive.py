"""Plan forward-only additions against PostgreSQL's interpretation of reviewed DDL."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, LiteralString, Never, cast

import psycopg
from psycopg import sql


@dataclass(frozen=True)
class Column:
    type: str
    collation: str
    required: bool
    default: str | None
    special: tuple[str, str]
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


def _catalog(db: psycopg.Connection[Any]) -> dict[str, Table]:
    # Both catalogs are read under the same schema name and search path so deparsed
    # expressions, including foreign-key references, are directly comparable.
    tables = {
        name: Table({}, {}, tuple(rules))
        for name, *rules in db.execute("""
            SELECT c.relname, c.relkind, c.relrowsecurity, c.relforcerowsecurity,
                   c.relacl::text, c.relowner,
                   ARRAY(SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t
                         WHERE t.tgrelid = c.oid AND NOT t.tgisinternal ORDER BY t.tgname),
                   ARRAY(SELECT pg_get_indexdef(i.indexrelid) FROM pg_index i
                         JOIN pg_class idx ON idx.oid = i.indexrelid
                         WHERE i.indrelid = c.oid AND NOT EXISTS (
                             SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid
                               AND k.conrelid = c.oid
                         ) ORDER BY idx.relname),
                   ARRAY(SELECT row(p.polname, p.polcmd, p.polpermissive, p.polroles,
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
        grants,
    ) in db.execute("""
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
               CASE WHEN a.attcollation = 0 THEN '' ELSE a.attcollation::regcollation::text END,
               a.attnotnull, pg_get_expr(d.adbin, d.adrelid),
               a.attgenerated, a.attidentity,
               COALESCE((SELECT jsonb_agg(jsonb_build_array(
                   acl.privilege_type, role.rolname, acl.is_grantable
               ) ORDER BY acl.privilege_type, acl.grantee, acl.grantor)
               FROM aclexplode(a.attacl) acl LEFT JOIN pg_roles role ON role.oid = acl.grantee),
               '[]'::jsonb)
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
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
            (generated, identity),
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
    if old.rules != new.rules:
        _refuse(table, "", "table access or index rules changed")
    additions = {
        name: col for name, col in new.columns.items() if name not in old.columns
    }
    for field, column in additions.items():
        if column.required and column.default is None:
            _refuse(table, field, "new required field has no default")
        if any(column.special):
            _refuse(table, field, "new field uses an unsupported storage rule")
    return additions


def _new_rules(
    table: str, old: Table, new: Table, fields: dict[str, Column]
) -> dict[str, Constraint]:
    for name, rule in old.constraints.items():
        if new.constraints.get(name) != rule:
            _refuse(table, ", ".join(rule.fields), "key or constraint changed")
    additions = {
        name: rule
        for name, rule in new.constraints.items()
        if name not in old.constraints
    }
    for rule in additions.values():
        if (
            rule.kind not in {"c", "f"}
            or not rule.fields
            or not set(rule.fields) <= fields.keys()
        ):
            _refuse(table, ", ".join(rule.fields), "key or constraint changed")
    return additions


def _add_constraint(
    db: psycopg.Connection[Any], table: str, name: str, rule: Constraint
) -> None:
    try:
        db.execute(
            sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(
                sql.Identifier("app_data", table),
                sql.Identifier(name),
                sql.SQL(cast(LiteralString, rule.definition)),
            )
        )
    except psycopg.IntegrityError:
        _refuse(
            table, ", ".join(rule.fields), "existing rows violate the new constraint"
        )


def _add_column(
    db: psycopg.Connection[Any], table: str, field: str, column: Column
) -> None:
    try:
        db.execute(
            sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(
                sql.Identifier("app_data", table),
                sql.Identifier(field),
                column.definition(),
            )
        )
    except (psycopg.IntegrityError, psycopg.DataError):
        _refuse(table, field, "existing rows cannot use the new field's default")


def _grant_column(
    db: psycopg.Connection[Any], table: str, field: str, column: Column
) -> None:
    for privilege, grantee, grantable in column.grants:
        db.execute(
            sql.SQL("GRANT {} ({}) ON {} TO {}{}").format(
                sql.SQL(cast(LiteralString, privilege)),
                sql.Identifier(field),
                sql.Identifier("app_data", table),
                sql.Identifier(grantee) if grantee is not None else sql.SQL("PUBLIC"),
                sql.SQL(" WITH GRANT OPTION" if grantable else ""),
            )
        )


def _move_table(db: psycopg.Connection[Any], table: str, target: Table) -> None:
    # Foreign keys are bound to relation IDs. Reinstall them after all new tables
    # have moved so they resolve to the retained tables in app_data.
    relation = sql.Identifier("batten_next_data", table)
    for name, rule in target.constraints.items():
        if rule.kind == "f":
            db.execute(
                sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                    relation,
                    sql.Identifier(name),
                )
            )
    db.execute(sql.SQL("ALTER TABLE {} SET SCHEMA app_data").format(relation))


def _schema_permissions(db: psycopg.Connection[Any]) -> tuple[Any, ...] | None:
    return db.execute(
        "SELECT nspowner, nspacl::text FROM pg_namespace WHERE nspname = 'app_data'"
    ).fetchone()


def apply_additions(
    db: psycopg.Connection[Any],
    ddl: Sequence[str],
    grant: Callable[[psycopg.Connection[Any]], None],
    show: Callable[[list[str]], None],
) -> None:
    db.execute("SET LOCAL search_path = pg_catalog")
    old = _catalog(db)
    acl = _schema_permissions(db)
    db.execute("ALTER SCHEMA app_data RENAME TO batten_previous_data")
    db.execute("CREATE SCHEMA app_data")
    for statement in ddl:
        db.execute(cast(LiteralString, statement))
    grant(db)
    new = _catalog(db)
    if _schema_permissions(db) != acl:
        raise ValueError("cannot readmit app_data: schema access rules changed")
    fields, rules, tables = _plan(old, new)
    show([
        *(f"add table {table}" for table in tables),
        *(
            f"add field {table}.{field}"
            for table, additions in fields.items()
            for field in additions
        ),
    ])
    db.execute("ALTER SCHEMA app_data RENAME TO batten_next_data")
    db.execute("ALTER SCHEMA batten_previous_data RENAME TO app_data")
    _apply(db, new, fields, rules, tables)


def _plan(
    old: dict[str, Table], new: dict[str, Table]
) -> tuple[dict[str, dict[str, Column]], dict[str, dict[str, Constraint]], list[str]]:
    fields, rules = {}, {}
    for table, previous in old.items():
        if table not in new:
            _refuse(table, "", "table was removed or renamed")
        fields[table] = _new_fields(table, previous, new[table])
        rules[table] = _new_rules(table, previous, new[table], fields[table])
    tables = [table for table in new if table not in old]
    for table in tables:
        if new[table].rules[0] != "r":
            _refuse(table, "", "new relation is not a regular table")
    return fields, rules, tables


def _apply(
    db: psycopg.Connection[Any],
    new: dict[str, Table],
    fields: dict[str, dict[str, Column]],
    rules: dict[str, dict[str, Constraint]],
    tables: list[str],
) -> None:
    for table, additions in fields.items():
        for field, column in additions.items():
            _add_column(db, table, field, column)
            _grant_column(db, table, field, column)
    for table in tables:
        _move_table(db, table, new[table])
        rules[table] = {
            name: rule
            for name, rule in new[table].constraints.items()
            if rule.kind == "f"
        }
    for table, constraints in rules.items():
        for name, rule in constraints.items():
            _add_constraint(db, table, name, rule)
    db.execute("DROP SCHEMA batten_next_data CASCADE")
    for table, actual in _catalog(db).items():
        expected = new[table]
        if actual != expected:
            _refuse(table, "", "storage rules differ after applying the additions")
