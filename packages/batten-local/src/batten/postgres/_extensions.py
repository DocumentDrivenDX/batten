"""Extensions a store component needs, and who may execute their functions.

PostgreSQL lets PUBLIC execute an extension's functions. UMF refuses to install or upgrade
tables in a database where its roles may execute a function outside their schema, so the stores
migration takes that right away and gives it to the stores' runtime role. It does so on every
run, because updating an extension can add functions.

Only the owner of a function can take the right away. Where the platform owns an extension's
functions, the operator can name that extension: the functions this login does not own then stay
open, and the run is refused if PUBLIC can execute anything else."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from psycopg import AsyncConnection, errors, sql

from ._model import Component, raw, runtime_role

LOG = logging.getLogger("batten.postgres")
FALLBACK_EXTENSIONS = {"vector": "lakebase_vector"}
# The names come from `regprocedure`, which PostgreSQL quotes; `search_path` is `pg_catalog`.
FUNCTIONS = """SELECT p.oid::regprocedure::text,
 pg_has_role(current_user, p.proowner, 'USAGE'),
 has_function_privilege(%(runtime)s, p.oid, 'EXECUTE')
 FROM pg_depend d JOIN pg_extension e ON e.oid = d.refobjid JOIN pg_proc p ON p.oid = d.objid
 WHERE d.deptype = 'e' AND d.classid = 'pg_proc'::regclass
 AND d.refclassid = 'pg_extension'::regclass AND e.extname = %(extension)s
 AND (NOT has_function_privilege(%(runtime)s, p.oid, 'EXECUTE') OR EXISTS (SELECT FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
  WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE'))"""
# System schemas are open by design. Nobody can call a plpgsql event trigger function.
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
    """Extensions are created by the provisioning identity, not the owner. Returns the
    schema each lives in, for `{vector_schema}`. With `private`, an extension whose functions
    stay executable by PUBLIC is refused, unless `platform` names it."""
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
    """Refuse when PUBLIC can execute a function that is not a member of an extension in
    `platform`."""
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
    # The operator accepted the functions of one extension, not those of its fallback.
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
    """Only a function's owner can revoke PUBLIC, and PostgreSQL only warns anyone else.
    Another stores schema may have closed the functions before: this runtime role still needs
    its grant. With `platform`, what this login owns is closed and the rest stays open."""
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
