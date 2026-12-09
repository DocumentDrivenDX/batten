"""Operator-run steps for a hosted database: role creation, adoption and preflight."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import errors, sql

GUARD_ROLES = ("batten_guard_owner", "batten_guard_runner", "batten_guard_batch")
FLAGS = (
    "rolcanlogin",
    "rolsuper",
    "rolbypassrls",
    "rolcreatedb",
    "rolcreaterole",
    "rolreplication",
)
PROBE_ROLE = "batten_preflight_probe"


def flags_of(connection: psycopg.Connection[Any], role: str) -> tuple[bool, ...] | None:
    row = connection.execute(
        sql.SQL("SELECT {} FROM pg_roles WHERE rolname = %s").format(
            sql.SQL(", ").join(map(sql.Identifier, FLAGS))
        ),
        (role,),
    ).fetchone()
    return None if row is None else tuple(row)


def create_guard_roles(connection: psycopg.Connection[Any], *, adopt: bool) -> None:
    """Create the three NOLOGIN guard roles, or with `adopt` verify roles an operator made
    through another route. Any flag that differs is a refusal: the roles carry the guard."""
    for role in GUARD_ROLES:
        if not adopt:
            connection.execute(
                sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role))
            )
        elif flags_of(connection, role) != (False,) * len(FLAGS):
            raise ValueError(
                "adopted guard role is missing or has unexpected attributes"
            )


def grant_runtime(connection: psycopg.Connection[Any], login: str) -> None:
    """The runtime login may `SET ROLE` to the runner but inherits nothing from it."""
    connection.execute(
        sql.SQL("GRANT batten_guard_runner TO {} WITH INHERIT FALSE, SET TRUE").format(
            sql.Identifier(login)
        )
    )


def create_login_role(
    connection: psycopg.Connection[Any], client_id: str, database: str
) -> None:
    """Lakebase: make the service principal a role (the Apps tutorial's sequence)."""
    connection.execute("CREATE EXTENSION IF NOT EXISTS databricks_auth")
    connection.execute(
        "SELECT databricks_create_role(%s, 'SERVICE_PRINCIPAL')", (client_id,)
    )
    connection.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(database), sql.Identifier(client_id)
        )
    )


def preflight(
    connection: psycopg.Connection[Any], runtime_role: str | None
) -> dict[str, Any]:
    """What provisioning needs, as codes only. Creates nothing: the one `CREATE ROLE` runs in
    a transaction that is rolled back."""
    row = connection.execute(
        "SELECT rolcreaterole, rolsuper, "
        "CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'databricks_superuser') "
        "THEN pg_has_role(current_user, 'databricks_superuser', 'MEMBER') ELSE false END, "
        "has_database_privilege(current_database(), 'CREATE'), "
        "EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'databricks_auth') "
        "FROM pg_roles WHERE rolname = current_user"
    ).fetchone()
    if row is None:
        raise ValueError("provisioning identity is not a role")
    report: dict[str, Any] = {
        "server_major": connection.info.server_version // 10000,
        "createrole": row[0],
        "superuser": row[1],
        "databricks_superuser": row[2],
        "database_create": row[3],
        "databricks_auth": row[4],
        "guard_roles": {role: _guard_state(connection, role) for role in GUARD_ROLES},
        "runtime_role": None
        if runtime_role is None
        else ("present" if flags_of(connection, runtime_role) else "absent"),
    }
    report["create_role"] = _probe_create(connection)
    return report


def _guard_state(connection: psycopg.Connection[Any], role: str) -> str:
    flags = flags_of(connection, role)
    if flags is None:
        return "absent"
    return "exact" if flags == (False,) * len(FLAGS) else "differs"


def _probe_create(connection: psycopg.Connection[Any]) -> str:
    try:
        connection.execute(
            sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(PROBE_ROLE))
        )
        return "ok"
    except errors.InsufficientPrivilege:
        return "refused"
    finally:
        connection.rollback()


__all__ = [
    "FLAGS",
    "GUARD_ROLES",
    "create_guard_roles",
    "create_login_role",
    "flags_of",
    "grant_runtime",
    "preflight",
]
