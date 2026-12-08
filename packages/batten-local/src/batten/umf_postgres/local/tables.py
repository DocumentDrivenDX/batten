"""Operator-run install and upgrade of UMF tables on a hosted database. The installation
reference UMF issues belongs to one database, so it is kept beside the tables, readable by
the runtime login only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from batten.umf_postgres.hosted_tables import META_SCHEMA, read_installation
from psycopg import sql
from psycopg.types.json import Jsonb
from umf_access.lifecycle import apply_table_migration, inspect_table_history
from umf_codegen import compile_table_migration

from ._deployment import JSON, compile_model, install, raw_binding


def _store(admin: Any, metadata: JSON, login: str) -> None:
    admin.execute(
        sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(META_SCHEMA))
    )
    admin.execute(
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {}.installation "
            "(only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row), metadata jsonb NOT NULL)"
        ).format(sql.Identifier(META_SCHEMA))
    )
    admin.execute(
        sql.SQL(
            "INSERT INTO {}.installation (metadata) VALUES (%s) "
            "ON CONFLICT (only_row) DO UPDATE SET metadata = EXCLUDED.metadata"
        ).format(sql.Identifier(META_SCHEMA)),
        (Jsonb(metadata),),
    )
    admin.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
            sql.Identifier(META_SCHEMA), sql.Identifier(login)
        )
    )
    admin.execute(
        sql.SQL("GRANT SELECT ON {}.installation TO {}").format(
            sql.Identifier(META_SCHEMA), sql.Identifier(login)
        )
    )


def install_tables(
    admin: Any,
    model: Path,
    configuration: JSON,
    people: dict[str, str],
    memberships: dict[str, list[str]],
    login: str,
    *,
    adopt_roles: bool = False,
) -> JSON:
    """The initial install, with the installation reference stored in the same transaction."""
    return install(
        admin,
        model,
        configuration,
        people,
        memberships,
        adopt_roles=adopt_roles,
        login=login,
        after=lambda connection, metadata: _store(connection, metadata, login),
    )


def plan_upgrade(
    admin: Any, previous: Path, upgrade: Path, migration_id: str
) -> tuple[JSON, JSON, str]:
    """The plan from the installed model to `upgrade`, the new bundle and the head digest
    the plan must be applied after. Reads the installed state; changes nothing."""
    installed = read_installation(admin)
    people: dict[str, str] = installed["people"]
    old, _ = compile_model(previous, installed["bundle"]["configuration"])
    if old["bundleDigest"] != installed["bundle"]["bundleDigest"]:
        raise ValueError("the previous model is not the installed one")
    with admin.transaction():
        admin.execute(
            sql.SQL("SET LOCAL ROLE {}").format(
                sql.Identifier(installed["bundle"]["configuration"]["ownerRole"])
            )
        )
        admin.execute("SET LOCAL search_path=pg_catalog")
        history: dict[str, Any] = dict(
            inspect_table_history(admin, old, person_roles=tuple(people.values()))
        )
    last = history["entries"][-1]
    new, _ = compile_model(upgrade, installed["bundle"]["configuration"])
    compiled = compile_table_migration(
        migration_id=migration_id,
        predecessor={"id": last["migrationId"], "digest": last["planDigest"]},
        previous_bundle=old,
        next_bundle=new,
    )
    if compiled["status"] != "compiled":
        raise ValueError("UMF table migration refused")
    return compiled["plan"], new, str(history["headDigest"])


def apply_upgrade(
    admin: Any, plan: JSON, new: JSON, approved: str, head: str, login: str
) -> JSON:
    """Apply the approved plan in one transaction as the owner role and record the new
    installation. The digest must be the one an operator saw in `--plan`."""
    if approved != plan["digest"]:
        raise ValueError("approved digest differs from the plan")
    installed = read_installation(admin)
    people: dict[str, str] = installed["people"]
    owner = installed["bundle"]["configuration"]["ownerRole"]
    with admin.transaction():
        admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(owner)))
        admin.execute("SET LOCAL search_path=pg_catalog")
        done = apply_table_migration(
            admin,
            plan,
            approved_digest=approved,
            expected_head=head,
            person_roles=tuple(people.values()),
        )
        admin.execute("RESET ROLE")
        metadata = {
            **installed,
            "bundle": new,
            "reference": done["installationReference"],
            "binding": raw_binding(new),
        }
        _store(admin, metadata, login)
    return metadata


__all__ = ["apply_upgrade", "install_tables", "plan_upgrade"]
