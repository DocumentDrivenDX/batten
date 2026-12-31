from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

GUARD_ROLES = ("batten_guard_owner", "batten_guard_runner", "batten_guard_batch")
FLAGS = (
    "rolcanlogin",
    "rolsuper",
    "rolbypassrls",
    "rolcreatedb",
    "rolcreaterole",
    "rolreplication",
)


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
    admin.execute(
        sql.SQL(
            "CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
        ).format(sql.Identifier(role))
    )


def inherit(admin: Any, granted: str, member: str) -> None:
    admin.execute(
        sql.SQL("GRANT {} TO {} WITH INHERIT TRUE, SET FALSE").format(
            sql.Identifier(granted), sql.Identifier(member)
        )
    )


def act_as(admin: Any, role: str, login: str) -> None:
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
    for role in _table_roles(configuration, people):
        if adopt:
            if flags_of(admin, role) != (False,) * len(FLAGS):
                raise ValueError("adopted role is missing or has unexpected attributes")
            continue
        create_table_role(admin, role)
    for role in people.values():
        inherit(admin, configuration["personRole"], role)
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


def create_guard_roles(connection: psycopg.Connection[Any]) -> None:
    for role in GUARD_ROLES:
        connection.execute(
            sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role))
        )


__all__ = [
    "FLAGS",
    "GUARD_ROLES",
    "create_guard_roles",
    "flags_of",
]
