"""The operator adds one named person to an installed table set (SD-033): their own role, its
grants, the installation's list of people and the row that records it, in one transaction
that UMF's check of the role set closes. Run as the identity that installed the tables."""

from __future__ import annotations

import re
from typing import Any

from batten.umf_postgres.hosted_tables import ADDED, META_SCHEMA, read_installation
from psycopg import sql
from psycopg.types.json import Jsonb

from .provision import act_as, create_table_role, inherit

LIMIT = 1024  # UMF checks at most this many person roles
USER_ID = re.compile(r"[0-9]{1,20}")
SUBJECT = re.compile(r"user:[^\s@,:]+@[^\s@,:]+")


def role_name(module: str, user_id: str) -> str:
    """A person's role is named from their workspace user id, never their login, so a login
    that passes to somebody else cannot name the old person's rows."""
    role = f"{module}_u{user_id}"
    if len(role.encode()) > 63:
        raise ValueError("malformed: the role name would exceed 63 bytes")
    return role


def add_person(
    admin: Any,
    subject: str,
    user_id: str,
    groups: list[str],
    login: str,
) -> dict[str, object]:
    """Add `subject` with its own role, or say it is there already. Every refusal changes
    nothing. `admin` is an autocommit connection as the installing identity."""
    from umf_access.lifecycle import inspect_table_history
    from umf_access.lifecycle.catalog import CatalogError

    if not SUBJECT.fullmatch(subject) or not USER_ID.fullmatch(user_id):
        raise ValueError("malformed: expected a login and a numeric workspace user id")
    groups = sorted(set(groups))
    with admin.transaction():
        # The lock a prepared install takes: one change of the table set at a time.
        admin.execute("SELECT pg_catalog.pg_advisory_xact_lock(1952542053, 1)")
        installed = read_installation(admin)
        configuration = installed["bundle"]["configuration"]
        people: dict[str, str] = dict(installed["people"])
        role = role_name(configuration["module"], user_id)
        unknown = [g for g in groups if g not in configuration["groupRoles"]]
        if unknown:
            raise ValueError("unknown_group: " + ", ".join(unknown))
        _check_login(admin, login, configuration["personRole"], people.values())
        _table(admin, login)
        found = admin.execute(
            sql.SQL(
                "SELECT subject, user_id, role, groups FROM {}.{}"
                " WHERE subject = %s OR user_id = %s OR role = %s"
            ).format(sql.Identifier(META_SCHEMA), sql.Identifier(ADDED)),
            (subject, user_id, role),
        ).fetchall()
        shown: dict[str, object] = {"subject": subject, "role": role, "groups": groups}
        if found == [(subject, user_id, role, groups)] and people.get(subject) == role:
            return {"status": "unchanged", **shown}
        if found or subject in people or _exists(admin, role):
            raise ValueError(
                "collision: the login, the user id or the role is already used"
            )
        if len(people) >= LIMIT:
            raise ValueError(f"limit: an installation holds at most {LIMIT} people")
        create_table_role(admin, role)
        inherit(admin, configuration["personRole"], role)
        for group in groups:
            inherit(admin, configuration["groupRoles"][group], role)
        act_as(admin, role, login)
        people[subject] = role
        admin.execute(
            sql.SQL("UPDATE {}.installation SET metadata = %s").format(
                sql.Identifier(META_SCHEMA)
            ),
            (Jsonb({**installed, "people": people}),),
        )
        admin.execute(
            sql.SQL(
                "INSERT INTO {}.{} (subject, user_id, role, groups) VALUES (%s, %s, %s, %s)"
            ).format(sql.Identifier(META_SCHEMA), sql.Identifier(ADDED)),
            (subject, user_id, role, groups),
        )
        admin.execute(
            sql.SQL("SET LOCAL ROLE {}").format(
                sql.Identifier(configuration["ownerRole"])
            )
        )
        admin.execute("SET LOCAL search_path=pg_catalog")
        try:
            inspect_table_history(
                admin, installed["bundle"], person_roles=tuple(people.values())
            )
        except CatalogError as error:
            raise ValueError(str(error)) from None
        admin.execute("RESET ROLE")
    return {"status": "added", **shown}


def _check_login(admin: Any, login: str, person: str, roles: Any) -> None:
    """`login` is the runtime login of this installation, and holds no right to make roles
    or hand out the person role: the running application must never hold it."""
    row = admin.execute(
        "SELECT rolcreaterole OR rolsuper,"
        " pg_catalog.pg_has_role(oid, %s, 'MEMBER WITH ADMIN OPTION')"
        " FROM pg_catalog.pg_roles WHERE rolname = %s",
        (person, login),
    ).fetchone()
    if row is None or any(
        admin.execute(
            "SELECT NOT pg_catalog.pg_has_role(%s, %s, 'SET')", (login, role)
        ).fetchone()
        != (False,)
        for role in roles
    ):
        raise ValueError("the login is not the runtime login of these tables")
    if any(row):
        raise ValueError(
            "runtime_login_too_strong: the runtime login may create roles or grant the "
            "person role"
        )


def _table(admin: Any, login: str) -> None:
    """The record of who was added, beside the installation row, readable by the login."""
    admin.execute(
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {}.{} ("
            "subject text PRIMARY KEY, user_id text NOT NULL UNIQUE,"
            " role text NOT NULL UNIQUE, groups text[] NOT NULL,"
            " added_at timestamptz NOT NULL DEFAULT now(),"
            " added_by text NOT NULL DEFAULT current_user)"
        ).format(sql.Identifier(META_SCHEMA), sql.Identifier(ADDED))
    )
    admin.execute(
        sql.SQL("GRANT SELECT ON {}.{} TO {}").format(
            sql.Identifier(META_SCHEMA), sql.Identifier(ADDED), sql.Identifier(login)
        )
    )


def _exists(admin: Any, role: str) -> bool:
    return (
        admin.execute(
            "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s", (role,)
        ).fetchone()
        is not None
    )
