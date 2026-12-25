from __future__ import annotations

import re
from typing import Any

import psycopg
from batten.umf_postgres.hosted_tables import ADDED, META_SCHEMA, read_installation
from psycopg import sql
from psycopg.types.json import Jsonb

from ._identity_key import shared_profile
from ._prepared_tables import lock_tables
from .provision import act_as, create_table_role, inherit

LIMIT = 1024
USER_ID = re.compile(r"[0-9]{1,20}")
SUBJECT = re.compile(r"user:[^\s@,:]+@[^\s@,:]+")


def role_name(module: str, user_id: str) -> str:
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
    if not SUBJECT.fullmatch(subject) or not USER_ID.fullmatch(user_id):
        raise ValueError("malformed: expected a login and a numeric workspace user id")
    groups = sorted(set(groups))
    with admin.transaction():
        lock_tables(admin)
        installed = read_installation(admin)
        configuration = installed["bundle"]["configuration"]
        if shared_profile(configuration):
            raise ValueError(
                "shared_profile: a shared installation admits people without a role each"
            )
        people: dict[str, str] = dict(installed["people"])
        role = role_name(configuration["module"], user_id)
        unknown = [g for g in groups if g not in configuration["groupRoles"]]
        if unknown:
            raise ValueError("unknown_group: " + ", ".join(unknown))
        _check_login(admin, login, installed)
        found = _recorded(admin, subject, user_id, role)
        shown: dict[str, object] = {"subject": subject, "role": role, "groups": groups}
        ours = found == [(subject, user_id, role, groups)]
        if ours and people.get(subject) == role:
            return {"status": "unchanged", **shown}
        repair = ours and subject not in people and _exists(admin, role)
        if not repair and (found or subject in people or _exists(admin, role)):
            raise ValueError(
                "collision: the login, the user id or the role is already used"
            )
        if len(people) >= LIMIT:
            raise ValueError(f"limit: an installation holds at most {LIMIT} people")
        _grant(admin, configuration, role, groups, login, create=not repair)
        people[subject] = role
        admin.execute(
            sql.SQL("UPDATE {}.installation SET metadata = %s").format(
                sql.Identifier(META_SCHEMA)
            ),
            (Jsonb({**installed, "people": people}),),
        )
        if not repair:
            admin.execute(
                sql.SQL(
                    "INSERT INTO {}.{} (subject, user_id, role, groups)"
                    " VALUES (%s, %s, %s, %s)"
                ).format(sql.Identifier(META_SCHEMA), sql.Identifier(ADDED)),
                (subject, user_id, role, groups),
            )
        _check_roles(admin, installed["bundle"], people)
    return {"status": "repaired" if repair else "added", **shown}


def _grant(
    admin: Any,
    configuration: dict[str, Any],
    role: str,
    groups: list[str],
    login: str,
    *,
    create: bool,
) -> None:
    try:
        if create:
            create_table_role(admin, role)
        inherit(admin, configuration["personRole"], role)
        for group in groups:
            inherit(admin, configuration["groupRoles"][group], role)
        act_as(admin, role, login)
        if create:
            _table(admin, login)
    except psycopg.errors.InsufficientPrivilege:
        raise ValueError(
            "not_permitted: this identity may not create the role or grant it; run the "
            "command as the identity that installed the tables"
        ) from None


def _check_roles(admin: Any, bundle: dict[str, Any], people: dict[str, str]) -> None:
    from umf_access.lifecycle import inspect_table_history
    from umf_access.lifecycle.catalog import CatalogError

    admin.execute(
        sql.SQL("SET LOCAL ROLE {}").format(
            sql.Identifier(bundle["configuration"]["ownerRole"])
        )
    )
    admin.execute("SET LOCAL search_path=pg_catalog")
    try:
        inspect_table_history(admin, bundle, person_roles=tuple(people.values()))
    except CatalogError as error:
        raise ValueError(str(error)) from None
    admin.execute("RESET ROLE")


def _recorded(admin: Any, subject: str, user_id: str, role: str) -> list[Any]:
    if admin.execute(
        "SELECT pg_catalog.to_regclass(%s)", (f"{META_SCHEMA}.{ADDED}",)
    ).fetchone() == (None,):
        return []
    return admin.execute(
        sql.SQL(
            "SELECT subject, user_id, role, groups FROM {}.{}"
            " WHERE subject = %s OR user_id = %s OR role = %s"
        ).format(sql.Identifier(META_SCHEMA), sql.Identifier(ADDED)),
        (subject, user_id, role),
    ).fetchall()


def _check_login(admin: Any, login: str, installed: dict[str, Any]) -> None:
    configuration = installed["bundle"]["configuration"]
    people = list(installed["people"].values())
    table_roles = [
        configuration["ownerRole"],
        configuration["personRole"],
        configuration["batchRole"],
        *configuration["groupRoles"].values(),
        *people,
    ]
    row = admin.execute(
        "SELECT r.rolcreaterole OR r.rolsuper OR EXISTS (SELECT FROM unnest(%s::text[]) n"
        "  WHERE pg_catalog.pg_has_role(r.oid, n, 'MEMBER WITH ADMIN OPTION')),"
        " EXISTS (SELECT FROM unnest(%s::text[]) n"
        "  WHERE pg_catalog.pg_has_role(r.oid, n, 'SET'))"
        " FROM pg_catalog.pg_roles r WHERE r.rolname = %s",
        (table_roles, people, login),
    ).fetchone()
    recorded = installed.get("installationSettings", {}).get("runtimeRole")
    if row is None or (recorded or login) != login or not row[1]:
        raise ValueError(
            "not_runtime_login: the login is not the runtime login of these tables"
        )
    if row[0]:
        raise ValueError(
            "runtime_login_too_strong: the runtime login is a superuser, may create "
            "roles or administers a table role"
        )


def _table(admin: Any, login: str) -> None:
    admin.execute(
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {}.{} ("
            "subject text PRIMARY KEY, user_id text NOT NULL UNIQUE,"
            " role text NOT NULL UNIQUE, groups text[] NOT NULL,"
            " added_at timestamptz NOT NULL DEFAULT now(),"
            " added_by text NOT NULL DEFAULT session_user)"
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
