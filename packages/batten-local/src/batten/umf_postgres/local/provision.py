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


def _table_roles(configuration: dict[str, Any], people: dict[str, str]) -> list[str]:
    return [
        configuration["ownerRole"],
        configuration["personRole"],
        configuration["batchRole"],
        *configuration["groupRoles"].values(),
        *people.values(),
    ]


def create_table_role(admin: Any, role: str) -> None:
    """A table role: no login and no special right. Every person's role is made this way, at
    installation and when the operator adds one later."""
    admin.execute(
        sql.SQL(
            "CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
        ).format(sql.Identifier(role))
    )


def inherit(admin: Any, granted: str, member: str) -> None:
    """`member` inherits what `granted` may do, and may not act as it."""
    admin.execute(
        sql.SQL("GRANT {} TO {} WITH INHERIT TRUE, SET FALSE").format(
            sql.Identifier(granted), sql.Identifier(member)
        )
    )


def act_as(admin: Any, role: str, login: str) -> None:
    """The runtime login may `SET ROLE` to `role` and inherits nothing from it."""
    admin.execute(
        sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT FALSE").format(
            sql.Identifier(role), sql.Identifier(login)
        )
    )


def provision_table_roles(
    admin: Any,
    configuration: dict[str, Any],
    people: dict[str, str],
    memberships: dict[str, list[str]],
    *,
    adopt: bool = False,
) -> None:
    """Create the NOLOGIN roles and their grants. With `adopt`, roles an operator created
    elsewhere are verified for the exact flags instead of created."""
    for role in _table_roles(configuration, people):
        if adopt:
            if flags_of(admin, role) != (False,) * len(FLAGS):
                raise ValueError("adopted role is missing or has unexpected attributes")
            continue
        create_table_role(admin, role)
    for role in people.values():
        inherit(admin, configuration["personRole"], role)
    # A provisioner without SUPERUSER is only ADMIN of roles it creates; it must be able to
    # SET ROLE to the owner to create the schema and run the migration as it.
    admin.execute(
        sql.SQL("GRANT {} TO CURRENT_USER WITH SET TRUE, INHERIT FALSE").format(
            sql.Identifier(configuration["ownerRole"])
        )
    )
    for group, subjects in memberships.items():
        for subject in subjects:
            inherit(admin, configuration["groupRoles"][group], people[subject])
    admin.execute(
        sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
            sql.Identifier(configuration["schema"]),
            sql.Identifier(configuration["ownerRole"]),
        )
    )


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


def grant_runtime(
    connection: psycopg.Connection[Any], login: str, *, entitlements: bool = False
) -> None:
    """The runtime login may `SET ROLE` to the runner but inherits nothing from it. With
    `entitlements` the same holds for the batch role, as which the host reads their rows."""
    roles = ["batten_guard_runner", *(["batten_guard_batch"] if entitlements else [])]
    connection.execute(
        sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
            sql.SQL(", ").join(map(sql.Identifier, roles)), sql.Identifier(login)
        )
    )


def acts_as_batch(connection: psycopg.Connection[Any], login: str) -> bool:
    """Whether `login` may act as the batch role."""
    return connection.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_auth_members m"
        " JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles r ON r.oid = m.member"
        " WHERE g.rolname = 'batten_guard_batch' AND r.rolname = %s)",
        (login,),
    ).fetchone() == (True,)


def withdraw_batch(connection: psycopg.Connection[Any], login: str) -> None:
    """The other half of `grant_runtime`: the login may no longer act as the batch role."""
    connection.execute(
        sql.SQL("REVOKE batten_guard_batch FROM {}").format(sql.Identifier(login))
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
    "acts_as_batch",
    "preflight",
    "withdraw_batch",
]
