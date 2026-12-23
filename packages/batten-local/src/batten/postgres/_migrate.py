"""Provisioning: roles, schema, grants and component migrations in one transaction."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import psycopg
from batten.umf_postgres.hosted import connection_failure
from psycopg import AsyncConnection, errors, sql

from ._extensions import check_open_functions, install_extensions
from ._model import (
    APPEND_ONLY_PRIVILEGES,
    PLATFORM_TABLE,
    Component,
    StoreUnavailable,
    check_component,
    check_schema,
    migration_digest,
    owner_role,
    raw,
    runtime_role,
)

LOCK_KEY = 0x4261_7474_656E_0001  # one constant for every Batten store installation
FLAGS = (
    "rolcanlogin",
    "rolsuper",
    "rolbypassrls",
    "rolcreatedb",
    "rolcreaterole",
    "rolreplication",
)
CREATE_FLAGS = "NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"


async def migrate(
    admin_conninfo: str,
    schema: str,
    logins: Sequence[str],
    components: Sequence[Component],
    *,
    password: Callable[[], Awaitable[str]] | None = None,
    adopt_roles: bool = False,
    private_extensions: bool = False,
    platform_extensions: Sequence[str] = (),
) -> dict[str, int]:
    """Bring `schema` to the version of `components`. Returns the newest installed version
    of each component. Idempotent; two concurrent runs serialize on an advisory lock.
    `private_extensions` refuses an extension whose functions PUBLIC can execute and this
    login cannot close; UMF tables need that. `platform_extensions` names the extensions whose
    functions may stay open because the platform owns them; then nothing else may be open.
    Refusals are `ValueError` naming a cause, never the connection string. A connection that
    cannot be made is `StoreUnavailable` with a code."""
    check_schema(schema)
    for component in components:
        check_component(component)
    kwargs: dict[str, Any] = {"application_name": "batten.store.migrate"}
    try:
        for attempt in range(2):
            if password is not None:
                kwargs["password"] = await password()
            try:
                opened = await AsyncConnection.connect(
                    admin_conninfo, autocommit=False, **kwargs
                )
            except psycopg.OperationalError as error:
                raise StoreUnavailable(code=connection_failure(error)) from None
            async with opened as conn:
                try:
                    return await _migrate(
                        conn,
                        schema,
                        logins,
                        components,
                        adopt_roles,
                        private_extensions,
                        platform_extensions,
                    )
                except errors.DuplicateObject:
                    # Another database of the cluster created a role at the same moment.
                    await conn.rollback()
                    if attempt:
                        raise
        raise ValueError("store migration failed")
    except psycopg.Error as error:
        state = error.sqlstate or "unknown"
        raise ValueError(f"store migration failed: {state}") from None


async def _migrate(
    conn: AsyncConnection[Any],
    schema: str,
    logins: Sequence[str],
    components: Sequence[Component],
    adopt_roles: bool,
    private_extensions: bool,
    platform_extensions: Sequence[str],
) -> dict[str, int]:
    owner, runtime = owner_role(schema), runtime_role(schema)
    ident = sql.Identifier
    await conn.execute(
        raw(
            "SET LOCAL lock_timeout = '5s'; SET LOCAL statement_timeout = '120s'; "
            "SET LOCAL search_path = pg_catalog"
        )
    )
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    if conn.info.server_version // 10000 != 18:
        raise ValueError("store server must be PostgreSQL 18")
    for role in (owner, runtime):
        await _role(conn, role, adopt_roles)
    await conn.execute(
        sql.SQL("GRANT {} TO current_user WITH INHERIT FALSE, SET TRUE").format(
            ident(owner)
        )
    )
    await _schema(conn, schema, owner)
    spaces = await install_extensions(
        conn,
        schema,
        components,
        private=private_extensions,
        platform=platform_extensions,
    )
    await conn.execute(sql.SQL("SET LOCAL ROLE {}").format(ident(owner)))
    await conn.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(ident(schema), ident(runtime))
    )
    await conn.execute("RESET ROLE")
    for login in logins:
        await conn.execute(
            sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
                ident(runtime), ident(login)
            )
        )
    await conn.execute(sql.SQL("SET LOCAL ROLE {}").format(ident(owner)))
    await _bookkeeping(conn, schema, runtime)
    await _record_platform(conn, schema, runtime, platform_extensions)
    installed = await _installed(conn, schema)
    result: dict[str, int] = {}
    for component in components:
        for migration in component.migrations:
            digest = migration_digest(migration, component)
            seen = installed.get((component.name, migration.version))
            if seen is not None:
                if seen != digest:
                    raise ValueError(f"store migration differs: {component.name}")
                continue
            await _apply(conn, schema, runtime, component, migration, digest, spaces)
        result[component.name] = max(
            [v for (n, v) in installed if n == component.name]
            + [m.version for m in component.migrations],
            default=0,
        )
    if platform_extensions:
        await check_open_functions(conn, platform_extensions)
    await conn.commit()
    return result


async def _role(conn: AsyncConnection[Any], role: str, adopt: bool) -> None:
    cur = await conn.execute(
        sql.SQL("SELECT {} FROM pg_roles WHERE rolname = %s").format(
            sql.SQL(", ").join(sql.Identifier(f) for f in FLAGS)
        ),
        (role,),
    )
    row = await cur.fetchone()
    if row is None:
        if adopt:
            raise ValueError(f"store role missing: {role}")
        await conn.execute(
            sql.SQL("CREATE ROLE {} " + CREATE_FLAGS).format(sql.Identifier(role))
        )
    elif any(row):
        raise ValueError(f"store role has unsupported attributes: {role}")


async def _schema(conn: AsyncConnection[Any], schema: str, owner: str) -> None:
    await conn.execute(
        sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(
            sql.Identifier(schema), sql.Identifier(owner)
        )
    )
    cur = await conn.execute(
        "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = %s",
        (schema,),
    )
    row = await cur.fetchone()
    if row is None or row[0] != owner:
        raise ValueError("store schema has a different owner")


async def _bookkeeping(conn: AsyncConnection[Any], schema: str, runtime: str) -> None:
    s = sql.Identifier(schema)
    await conn.execute(
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {}.store_migrations ("
            'component text COLLATE "C" NOT NULL, version int NOT NULL,'
            " digest text NOT NULL, additive boolean NOT NULL,"
            " applied_at timestamptz NOT NULL DEFAULT now(),"
            " applied_by text NOT NULL DEFAULT session_user,"
            " PRIMARY KEY (component, version))"
        ).format(s)
    )
    await conn.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION {}.store_refuse_change() RETURNS trigger"
            " LANGUAGE plpgsql AS $body$ BEGIN"
            " RAISE EXCEPTION 'store table is append-only'"
            " USING ERRCODE = 'restrict_violation'; END $body$"
        ).format(s)
    )
    # PostgreSQL lets PUBLIC execute every new function. Triggers do not need it: the right
    # is checked when the owner creates the trigger. `migrate` runs this every time, so it
    # also repairs a schema an older release installed.
    await conn.execute(
        sql.SQL("REVOKE ALL ON FUNCTION {}.store_refuse_change() FROM PUBLIC").format(s)
    )
    await conn.execute(
        sql.SQL("GRANT SELECT ON {}.store_migrations TO {}").format(
            s, sql.Identifier(runtime)
        )
    )


async def _record_platform(
    conn: AsyncConnection[Any], schema: str, runtime: str, names: Sequence[str]
) -> None:
    """Keep what this run's operator accepted, for the host to read at start."""
    table = sql.Identifier(schema, PLATFORM_TABLE)
    await conn.execute(
        sql.SQL(
            'CREATE TABLE IF NOT EXISTS {} (extension text COLLATE "C" PRIMARY KEY,'
            " accepted_at timestamptz NOT NULL DEFAULT now(),"
            " accepted_by text NOT NULL DEFAULT session_user)"
        ).format(table)
    )
    await conn.execute(
        sql.SQL("DELETE FROM {} WHERE extension <> ALL(%s)").format(table),
        (list(names),),
    )
    for name in names:
        await conn.execute(
            sql.SQL(
                "INSERT INTO {} (extension) VALUES (%s) ON CONFLICT DO NOTHING"
            ).format(table),
            (name,),
        )
    await conn.execute(
        sql.SQL("GRANT SELECT ON {} TO {}").format(table, sql.Identifier(runtime))
    )


async def _installed(
    conn: AsyncConnection[Any], schema: str
) -> dict[tuple[str, int], str]:
    cur = await conn.execute(
        sql.SQL("SELECT component, version, digest FROM {}.store_migrations").format(
            sql.Identifier(schema)
        )
    )
    return {(r[0], r[1]): r[2] for r in await cur.fetchall()}


async def _apply(
    conn: AsyncConnection[Any],
    schema: str,
    runtime: str,
    component: Component,
    migration: Any,
    digest: str,
    spaces: dict[str, str],
) -> None:
    quoted = '"' + schema + '"'
    vector = '"' + spaces.get("vector", schema) + '"'
    for statement in migration.statements:
        text = statement.replace("{schema}", quoted).replace("{vector_schema}", vector)
        await conn.execute(raw(text))
    s, r = sql.Identifier(schema), sql.Identifier(runtime)
    for grant in migration.grants:
        await conn.execute(
            sql.SQL("GRANT {} ON TABLE {}.{} TO {}").format(
                sql.SQL(", ").join(sql.SQL(p) for p in grant.privileges),
                s,
                sql.Identifier(grant.table),
                r,
            )
        )
    for table in migration.append_only:
        t = sql.Identifier(table)
        await conn.execute(
            sql.SQL("GRANT {} ON TABLE {}.{} TO {}").format(
                sql.SQL(", ").join(sql.SQL(p) for p in APPEND_ONLY_PRIVILEGES), s, t, r
            )
        )
        await conn.execute(
            sql.SQL(
                "CREATE TRIGGER {} BEFORE UPDATE OR DELETE ON {}.{}"
                " FOR EACH ROW EXECUTE FUNCTION {}.store_refuse_change()"
            ).format(sql.Identifier(f"{table}_refuse_row"), s, t, s)
        )
        await conn.execute(
            sql.SQL(
                "CREATE TRIGGER {} BEFORE TRUNCATE ON {}.{}"
                " FOR EACH STATEMENT EXECUTE FUNCTION {}.store_refuse_change()"
            ).format(sql.Identifier(f"{table}_refuse_truncate"), s, t, s)
        )
    await conn.execute(
        sql.SQL(
            "INSERT INTO {}.store_migrations (component, version, digest, additive)"
            " VALUES (%s, %s, %s, %s)"
        ).format(s),
        (component.name, migration.version, digest, migration.additive),
    )
