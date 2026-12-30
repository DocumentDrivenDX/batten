"""The storage rules of a store's application tables, read from PostgreSQL's catalog."""

from dataclasses import dataclass
from typing import Any, LiteralString, cast

import psycopg
from psycopg import sql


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
    target: str | None


@dataclass(frozen=True)
class Table:
    columns: dict[str, Column]
    constraints: dict[str, Constraint]
    rules: tuple[Any, ...]
    grants: list[tuple[str, str, bool]]


def catalog(db: psycopg.Connection[Any]) -> dict[str, Table]:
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
    for table, name, kind, fields, definition, target in db.execute("""
        SELECT c.relname, k.conname, k.contype,
               ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS f(num, ord)
                     JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = f.num
                     ORDER BY f.ord),
               pg_get_constraintdef(k.oid), f.relname
        FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
        LEFT JOIN pg_class f ON f.oid = k.confrelid
        WHERE c.relnamespace = 'app_data'::regnamespace AND k.contype <> 'n'
        ORDER BY c.relname, k.conname
    """):
        tables[table].constraints[name] = Constraint(
            kind, tuple(fields), definition, target
        )
    return tables


def schema_permissions(db: psycopg.Connection[Any]) -> list[Any]:
    return list(
        db.execute("""
        SELECT pg_get_userbyid(acl.grantee), acl.privilege_type, acl.is_grantable
        FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) acl
        WHERE n.nspname = 'app_data' AND acl.grantee <> n.nspowner
        ORDER BY 1, 2, 3
    """)
    )
