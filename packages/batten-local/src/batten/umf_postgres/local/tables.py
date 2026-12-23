from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from batten.umf_postgres.hosted_tables import read_installation
from psycopg import sql

from ._identity_key import (
    DatabricksKeyStore,
    FileKeyStore,
    KeyStore,
    encode,
    key_ids,
    new_key,
    remove_key,
    shared_profile,
    shown,
    write_key,
)
from ._people import add_person
from ._prepared_tables import (
    accepted_change,
    lock_tables,
    refuse_seed_sets,
    store,
    tolerated_change,
)
from ._prepared_tables import apply_upgrade as apply_prepared_upgrade
from ._prepared_tables import describe_upgrade as describe_prepared_upgrade
from ._prepared_tables import install as install_prepared_tables

if TYPE_CHECKING:
    from collections.abc import Callable

    from ._deployment import JSON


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
    from ._deployment import install

    return install(
        admin,
        model,
        configuration,
        people,
        memberships,
        adopt_roles=adopt_roles,
        login=login,
        after=lambda connection, metadata: store(connection, metadata, login),
    )


def prepare_install(source: bytes, configuration: Any) -> tuple[bytes, bytes, str]:
    return _prepare(source, configuration, lambda _bundle, initial: [initial])


def prepare_upgrade(
    source: bytes,
    configuration: Any,
    previous: bytes,
    previous_migration: bytes,
    migration_id: str,
) -> tuple[bytes, bytes, str]:
    def following(bundle: JSON, _initial: JSON) -> list[JSON]:
        from umf_codegen import compile_table_migration

        from ._deployment import compile_source

        *earlier, last = json.loads(previous_migration)["plans"]
        old, _ = compile_source(previous.decode(), last["next"]["configuration"])
        if old != last["next"]:
            raise ValueError(
                "the previous migration does not end at the previous model"
            )
        compiled = compile_table_migration(
            migration_id=migration_id,
            predecessor={"id": last["id"], "digest": last["digest"]},
            previous_bundle=old,
            next_bundle=bundle,
            options=_options(accepted_change(old, bundle)),
        )
        if compiled["status"] != "compiled":
            reasons = (f"{d['message']} ({d['path']})" for d in compiled["diagnostics"])
            raise ValueError(f"UMF table migration refused: {'; '.join(reasons)}")
        return [*earlier, last, compiled["plan"]]

    return _prepare(source, configuration, following)


def _prepare(
    source: bytes, configuration: Any, chain: Callable[[JSON, JSON], list[JSON]]
) -> tuple[bytes, bytes, str]:
    try:
        from umf_access.build.migrations import prepare_table_migrations
        from umf_access.lifecycle.catalog import CatalogError

        from ._deployment import compile_source, raw_binding
    except ImportError:
        raise ValueError(
            "install novirhyza-batten-local[authoring] to prepare a migration"
        ) from None
    bundle, initial = compile_source(source.decode(), configuration)
    plans = chain(bundle, initial)
    approve = str(plans[-1]["digest"])
    refuse_seed_sets(plans, approve)
    try:
        migration = prepare_table_migrations(plans)
    except CatalogError as error:
        raise ValueError(str(error)) from None
    return migration, json.dumps(raw_binding(bundle)).encode(), approve


def grant_batch(admin: Any, login: str) -> str:
    role: str = read_installation(admin)["bundle"]["configuration"]["batchRole"]
    admin.execute(
        sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT FALSE").format(
            sql.Identifier(role), sql.Identifier(login)
        )
    )
    return role


def _shared_configuration(admin: Any) -> JSON:
    configuration: JSON = read_installation(admin)["bundle"]["configuration"]
    if not shared_profile(configuration):
        raise ValueError("per_person_profile: the installation holds no signing key")
    return configuration


def add_identity_key(admin: Any, store: KeyStore) -> JSON:
    with admin.transaction():
        lock_tables(admin)
        configuration = _shared_configuration(admin)
        key = new_key()
        write_key(admin, configuration, *key)
    try:
        store.put(encode(*key))
    except BaseException:
        with admin.transaction():
            remove_key(admin, configuration, key[0])
        raise
    with admin.transaction():
        held = key_ids(admin, configuration)
    return {"added": shown(*key), "keys": held}


def retire_identity_key(admin: Any, key_id: str) -> JSON:
    with admin.transaction():
        lock_tables(admin)
        configuration = _shared_configuration(admin)
        held = key_ids(admin, configuration)
        if key_id not in held:
            raise ValueError("unknown_key: the installation holds no key with that id")
        if len(held) == 1:
            raise ValueError("last_key: add the new key before removing the old one")
        remove_key(admin, configuration, key_id)
    return {"removed": key_id, "keys": [k for k in held if k != key_id]}


def _options(changes: JSON) -> JSON | None:
    return (
        {"version": "umf.table-migration-options/0.8", **changes} if changes else None
    )


def plan_upgrade(
    admin: Any,
    previous: Path,
    upgrade: Path,
    migration_id: str,
    configuration: JSON | None = None,
) -> tuple[JSON, JSON, str]:
    from umf_access.lifecycle import inspect_table_history
    from umf_codegen import compile_table_migration

    from ._deployment import compile_model

    installed = read_installation(admin)
    people: dict[str, str] = installed["people"]
    current = installed["bundle"]["configuration"]
    configuration = current if configuration is None else configuration
    changes = tolerated_change(current, configuration)
    old, _ = compile_model(previous, current)
    if old["bundleDigest"] != installed["bundle"]["bundleDigest"]:
        raise ValueError("the previous model is not the installed one")
    with admin.transaction():
        admin.execute(
            sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(current["ownerRole"]))
        )
        admin.execute("SET LOCAL search_path=pg_catalog")
        if changes:
            head, last = _recorded_head(admin, installed)
        else:
            history: dict[str, Any] = dict(
                inspect_table_history(admin, old, person_roles=tuple(people.values()))
            )
            head, last = history["headDigest"], history["entries"][-1]
    new, _ = compile_model(upgrade, configuration)
    compiled = compile_table_migration(
        migration_id=migration_id,
        predecessor={"id": last["migrationId"], "digest": last["planDigest"]},
        previous_bundle=old,
        next_bundle=new,
        options=_options(changes),
    )
    if compiled["status"] != "compiled":
        raise ValueError("UMF table migration refused")
    return compiled["plan"], new, str(head)


def _recorded_head(admin: Any, installed: JSON) -> tuple[str, JSON]:
    reference = installed["reference"]
    row = admin.execute(
        sql.SQL(
            "SELECT migration_id FROM {}.umf_lifecycle_history WHERE entry_digest = %s"
        ).format(sql.Identifier(installed["bundle"]["configuration"]["schema"])),
        (reference["headDigest"],),
    ).fetchone()
    if row is None:
        raise ValueError("the installation record differs from the installed head")
    return reference["headDigest"], {
        "migrationId": row[0],
        "planDigest": reference["planDigest"],
    }


def apply_upgrade(
    admin: Any, plan: JSON, new: JSON, approved: str, head: str, login: str
) -> JSON:
    from umf_access.lifecycle import apply_table_migration

    from ._deployment import raw_binding

    if approved != plan["digest"]:
        raise ValueError("approved digest differs from the plan")
    with admin.transaction():
        lock_tables(admin)
        installed = read_installation(admin)
        people: dict[str, str] = installed["people"]
        accepted_change(installed["bundle"], new)
        owner = installed["bundle"]["configuration"]["ownerRole"]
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
        store(admin, metadata, login)
    return metadata


__all__ = [
    "DatabricksKeyStore",
    "FileKeyStore",
    "add_identity_key",
    "add_person",
    "apply_prepared_upgrade",
    "apply_upgrade",
    "describe_prepared_upgrade",
    "grant_batch",
    "install_prepared_tables",
    "install_tables",
    "plan_upgrade",
    "prepare_install",
    "prepare_upgrade",
    "refuse_seed_sets",
    "retire_identity_key",
    "tolerated_change",
]
