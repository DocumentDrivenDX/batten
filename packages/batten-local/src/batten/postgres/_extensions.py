from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from psycopg import AsyncConnection, errors, sql

from ._model import Component, raw, runtime_role

LOG = logging.getLogger("batten.postgres")
FALLBACK_EXTENSIONS = {"vector": "lakebase_vector"}
FUNCTIONS = """SELECT p.oid::regprocedure::text,
 pg_has_role(current_user, p.proowner, 'USAGE'),
 has_function_privilege(%(runtime)s, p.oid, 'EXECUTE')
 FROM pg_depend d JOIN pg_extension e ON e.oid = d.refobjid JOIN pg_proc p ON p.oid = d.objid
 WHERE d.deptype = 'e' AND d.classid = 'pg_proc'::regclass
 AND d.refclassid = 'pg_extension'::regclass AND e.extname = %(extension)s
 AND (NOT has_function_privilege(%(runtime)s, p.oid, 'EXECUTE') OR EXISTS (SELECT FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
  WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE'))"""
OPEN = """SELECT p.oid::regprocedure::text FROM pg_proc p
 JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
 WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
 AND has_function_privilege('public', p.oid, 'EXECUTE')
 AND NOT (l.lanname = 'plpgsql' AND p.prorettype = 'event_trigger'::regtype)
 AND NOT EXISTS (SELECT FROM pg_depend d JOIN pg_extension e ON e.oid = d.refobjid
  WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
  AND d.refclassid = 'pg_extension'::regclass AND e.extname = ANY(%s))
 ORDER BY 1 LIMIT 1"""
WHERE = (
    "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n"
    " ON n.oid = e.extnamespace WHERE e.extname = %s"
)


async def install_extensions(
    conn: AsyncConnection[Any],
    schema: str,
    components: Sequence[Component],
    *,
    private: bool,
    platform: Sequence[str] = (),
) -> dict[str, str]:
    needed = sorted({e for c in components for e in c.extensions})
    unknown = sorted(set(platform) - set(needed))
    if unknown:
        raise ValueError(f"store platform extension not needed: {unknown[0]}")
    found: dict[str, str] = {}
    for name in needed:
        found[name] = await _extension(conn, schema, name, private, name in platform)
    return found


async def check_open_functions(
    conn: AsyncConnection[Any], platform: Sequence[str]
) -> None:
    row = await (await conn.execute(OPEN, (list(platform),))).fetchone()
    if row is not None:
        raise ValueError(f"function executable by every role: {row[0]}")


async def _extension(
    conn: AsyncConnection[Any], schema: str, name: str, private: bool, platform: bool
) -> str:
    installed = name
    row = await (await conn.execute(WHERE, (name,))).fetchone()
    if row is None:
        candidates = [
            name,
            *([FALLBACK_EXTENSIONS[name]] if name in FALLBACK_EXTENSIONS else []),
        ]
        for candidate in candidates:
            try:
                async with conn.transaction():
                    await conn.execute(
                        sql.SQL(
                            "CREATE EXTENSION IF NOT EXISTS {} WITH SCHEMA {}"
                        ).format(sql.Identifier(candidate), sql.Identifier(schema))
                    )
            except (errors.FeatureNotSupported, errors.UndefinedFile):
                continue
            row = await (await conn.execute(WHERE, (name,))).fetchone()
            if row is None:
                installed = candidate
                row = await (await conn.execute(WHERE, (candidate,))).fetchone()
            break
    if row is None or (platform and installed != name):
        raise ValueError(f"store extension unavailable: {name}")
    space: str = row[0]
    runtime = runtime_role(schema)
    await conn.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
            sql.Identifier(space), sql.Identifier(runtime)
        )
    )
    await _close(conn, installed, runtime, private, platform)
    return space


async def _close(
    conn: AsyncConnection[Any],
    extension: str,
    runtime: str,
    private: bool,
    platform: bool,
) -> None:
    given = {"extension": extension, "runtime": runtime}
    rows = await (await conn.execute(FUNCTIONS, given)).fetchall()
    if not rows:
        return
    owned = [name for name, mine, _ in rows if mine]
    if platform:
        if len(owned) == len(rows):
            raise ValueError(f"store extension is not platform-owned: {extension}")
        if not all(usable for _, mine, usable in rows if not mine):
            raise ValueError(f"store extension functions not owned: {extension}")
        if not owned:
            return
    elif len(owned) < len(rows):
        if private or not all(usable for _, _, usable in rows):
            raise ValueError(f"store extension functions not owned: {extension}")
        LOG.warning(
            "PUBLIC can execute the functions of extension %s, and this login does not own "
            "them: UMF tables cannot be installed in this database",
            extension,
        )
        return
    functions = ", ".join(owned)
    await conn.execute(raw(f"REVOKE EXECUTE ON ROUTINE {functions} FROM PUBLIC"))
    await conn.execute(
        raw(f"GRANT EXECUTE ON ROUTINE {functions} TO ") + sql.Identifier(runtime)
    )
