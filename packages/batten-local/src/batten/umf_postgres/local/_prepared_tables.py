"""Apply an approved hosted table upgrade using only runtime artifacts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from batten.umf_postgres.hosted_tables import META_SCHEMA, read_installation
from psycopg import sql
from psycopg.types.json import Jsonb

if TYPE_CHECKING:
    from collections.abc import Callable

    apply_prepared_table_migration: Callable[..., dict[str, Any]]
    describe_prepared_table_migration: Callable[..., dict[str, Any]]
else:

    def apply_prepared_table_migration(*args, **kwargs):
        try:
            from umf_migration_runtime import CatalogError
            from umf_migration_runtime import apply_prepared_table_migration as apply
        except ImportError:
            raise ValueError(
                "install the pinned UMF migration runtime for prepared upgrades"
            ) from None
        try:
            return apply(*args, **kwargs)
        except CatalogError as error:
            raise ValueError(str(error)) from None

    def describe_prepared_table_migration(*args, **kwargs):
        try:
            from umf_migration_runtime import CatalogError
            from umf_migration_runtime import (
                describe_prepared_table_migration as describe,
            )
        except ImportError:
            raise ValueError(
                "install the pinned UMF migration runtime for prepared upgrades"
            ) from None
        try:
            return describe(*args, **kwargs)
        except CatalogError as error:
            raise ValueError(str(error)) from None


def store(admin: Any, metadata: dict[str, Any], login: str) -> None:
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


def apply_upgrade(
    admin: Any,
    migration: bytes,
    binding: dict[str, Any],
    *,
    artifact_digest: str,
    approved: str,
    head: str,
    login: str,
    replay_head: str | None = None,
) -> str:
    selected = describe_prepared_table_migration(
        migration,
        trusted_artifact_digest=artifact_digest,
        approved_digest=approved,
    )
    bundle = selected["bundle"]
    configuration = bundle["configuration"]
    if (
        binding["modelJson"] != bundle["source"]["utf8"]
        or binding["modelSha256"] != bundle["sourceDigest"]
        or binding["schema"] != configuration["schema"]
        or binding["nativeLifecycle"]
        != {
            "version": "umf.table-lifecycle/0.1",
            "module": configuration["module"],
            "deploymentDigest": bundle["bundleDigest"],
            "configurationDigest": bundle["configurationDigest"],
        }
    ):
        raise ValueError("prepared table binding differs from the approved migration")

    with admin.transaction():
        installed = read_installation(admin)
        installed_head = installed["reference"]["headDigest"]
        replay = replay_head is not None and installed_head == replay_head
        expected_bundle = (
            bundle["bundleDigest"] if replay else selected["fromBundleDigest"]
        )
        if (
            expected_bundle != installed["bundle"]["bundleDigest"]
            or (installed_head != head and not replay)
            or installed["bundle"]["configuration"] != configuration
            or (replay and installed["binding"] != binding)
        ):
            raise ValueError("prepared table migration differs from the installed head")
        admin.execute(
            sql.SQL("SET LOCAL ROLE {}").format(
                sql.Identifier(configuration["ownerRole"])
            )
        )
        admin.execute("SET LOCAL search_path=pg_catalog")
        result = apply_prepared_table_migration(
            admin,
            migration,
            trusted_artifact_digest=artifact_digest,
            approved_digest=approved,
            expected_head=head,
            expected_replay_head=replay_head,
            person_roles=tuple(installed["people"].values()),
        )
        admin.execute("RESET ROLE")
        if result["status"] == "already-applied":
            return str(result["headDigest"])
        store(
            admin,
            {
                **installed,
                "bundle": bundle,
                "binding": binding,
                "reference": result["installationReference"],
            },
            login,
        )
    return str(result["headDigest"])
