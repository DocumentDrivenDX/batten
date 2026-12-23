"""Install or upgrade hosted tables using approved runtime artifacts."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from batten.umf_postgres.hosted_tables import META_SCHEMA, read_installation
from psycopg import sql
from psycopg.types.json import Jsonb

from ._identity_key import KeyStore, encode, new_key, shared_profile, shown, write_key
from .provision import act_as, provision_table_roles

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
                "install the pinned UMF migration runtime for prepared migrations"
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
                "install the pinned UMF migration runtime for prepared migrations"
            ) from None
        try:
            return describe(*args, **kwargs)
        except CatalogError as error:
            raise ValueError(str(error)) from None


# What an operator accepts of the platform. UMF changes these lists, and nothing else of an
# installed configuration, with a migration that does only that.
TOLERATED_LISTS = ("toleratedFunctions", "toleratedGrantees", "toleratedExtensions")


def tolerated_change(
    installed: dict[str, Any], configuration: dict[str, Any]
) -> dict[str, dict[str, list[str]]]:
    """The names a new configuration adds to and removes from each of the lists, without
    the lists that stay. Any other difference is refused."""
    before, after = (
        {key: value for key, value in c.items() if key not in TOLERATED_LISTS}
        for c in (installed, configuration)
    )
    if before != after:
        raise ValueError(
            "only the tolerated lists of the installed configuration can change"
        )
    changes = {}
    for key in TOLERATED_LISTS:
        old, new = installed.get(key, []), configuration.get(key, [])
        if old != new:
            changes[key] = {
                "add": [name for name in new if name not in old],
                "remove": [name for name in old if name not in new],
            }
    return changes


def accepted_change(
    installed: dict[str, Any], bundle: dict[str, Any]
) -> dict[str, dict[str, list[str]]]:
    """`tolerated_change` between two bundles, where a change of a list must be alone: the
    operator approves either a model or what the platform may do, never both at once."""
    changes = tolerated_change(installed["configuration"], bundle["configuration"])
    if changes and bundle["sourceDigest"] != installed["sourceDigest"]:
        raise ValueError(
            "a migration changes the model or the tolerated lists, not both"
        )
    return changes


def refuse_seed_sets(plans: list[dict[str, Any]], approved: str) -> None:
    """UMF's prepared path runs no seed rows and says only that an effect is unsupported. Every
    other fault of the artifact is left to UMF."""
    for plan in plans:
        seeds = plan["seedExecution"]
        if plan["digest"] == approved and isinstance(seeds, dict):
            raise ValueError(
                f"the model has seed rows, which a prepared migration cannot install: "
                f"{', '.join(seeds['sets'])}. Prepare it from a model without seed sets and "
                "add the rows through the application's operations"
            )


def lock_tables(admin: Any) -> None:
    """One change of the installed table set at a time, in this database: an install, an
    upgrade or an added person. Each reads the installation row after it, in the same
    transaction, so none writes back a row another has changed since."""
    admin.execute("SELECT pg_catalog.pg_advisory_xact_lock(1952542053, 1)")


def store(
    admin: Any,
    metadata: dict[str, Any],
    login: str | None,
    *,
    person_roles: tuple[str, ...] = (),
) -> None:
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
    if login is None:
        return
    for role in person_roles:
        act_as(admin, role, login)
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


def check_binding(bundle: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any]:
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

    return configuration


def install(
    admin: Any,
    migration: bytes,
    binding: dict[str, Any],
    *,
    artifact_digest: str,
    approved: str,
    login: str | None,
    people: dict[str, str],
    memberships: dict[str, list[str]],
    adopt_roles: bool = False,
    replay_head: str | None = None,
    identity: KeyStore | None = None,
) -> dict[str, Any]:
    """The initial install in one transaction. On the shared profile (SD-035 3.2) there are no
    people: the runtime login may act as the person and batch roles only, and a new signing key
    goes to UMF's key table and to `identity`, the host's secret store, before the commit. The
    result has the head and, on the shared profile, the key's id and fingerprint."""
    selected = describe_prepared_table_migration(
        migration,
        trusted_artifact_digest=artifact_digest,
        approved_digest=approved,
    )
    if selected["fromBundleDigest"] is not None:
        raise ValueError("prepared installation requires the initial migration")
    bundle = selected["bundle"]
    configuration = check_binding(bundle, binding)
    if admin.info.server_version // 10000 != 18:
        raise ValueError("PostgreSQL 18 required")
    shared = shared_profile(configuration)
    if shared:
        check_shared(configuration, people, memberships, login)
        if identity is None:
            raise ValueError(
                "shared_profile: name the host's identity key store "
                "(--identity-key-file or --identity-key-secret)"
            )
    elif identity is not None:
        raise ValueError("an identity key store applies to a shared installation only")
    elif not people or len(set(people.values())) != len(people):
        raise ValueError("prepared installation requires distinct person roles")
    settings = {
        "runtimeRole": login,
        "memberships": memberships,
        "adoptRoles": adopt_roles,
    }
    key: tuple[str, bytes] | None = None
    stored = False
    try:
        with admin.transaction():
            head = _install(
                admin,
                migration,
                bundle,
                binding,
                configuration,
                artifact_digest=artifact_digest,
                approved=approved,
                login=login,
                people=people,
                memberships=memberships,
                settings=settings,
                adopt_roles=adopt_roles,
                replay_head=replay_head,
            )
            if identity is not None and head[1]:
                key = new_key()
                write_key(admin, configuration, *key)
                identity.put(encode(*key))
                stored = True
    except BaseException:
        if stored and identity is not None:
            identity.discard()
        raise
    return {"head": head[0], **({"identityKey": shown(*key)} if key else {})}


def check_shared(
    configuration: dict[str, Any],
    people: dict[str, str],
    memberships: dict[str, list[str]],
    login: str | None,
) -> None:
    """A shared installation names nobody, and its one runtime login signs for people and
    batch work alike (SD-035 3.2)."""
    if people or memberships:
        raise ValueError(
            "shared_profile: a shared installation names no people and no memberships"
        )
    if configuration.get("identityHostLogin") != login:
        raise ValueError(
            "shared_profile: --login must be the configuration's identityHostLogin"
        )
    if "identityBatchLogin" in configuration:
        raise ValueError(
            "shared_profile: the runtime login does batch work too; "
            "remove identityBatchLogin from the configuration"
        )


def _install(
    admin: Any,
    migration: bytes,
    bundle: dict[str, Any],
    binding: dict[str, Any],
    configuration: dict[str, Any],
    *,
    artifact_digest: str,
    approved: str,
    login: str | None,
    people: dict[str, str],
    memberships: dict[str, list[str]],
    settings: dict[str, Any],
    adopt_roles: bool,
    replay_head: str | None,
) -> tuple[str, bool]:
    """The head, and whether this call applied the migration."""
    lock_tables(admin)
    if replay_head is None:
        if admin.execute(
            "SELECT pg_catalog.to_regclass('batten_tables.installation')"
        ).fetchone() != (None,):
            raise ValueError("table installation already exists")
        provision_table_roles(
            admin, configuration, people, memberships, adopt=adopt_roles
        )
        if shared_profile(configuration) and login is not None:
            act_as(admin, configuration["personRole"], login)
            act_as(admin, configuration["batchRole"], login)
    else:
        installed = read_installation(admin)
        if (
            installed["bundle"] != bundle
            or installed["binding"] != binding
            or installed["people"] != people
            or installed["installationSettings"] != settings
            or installed["reference"]["headDigest"] != replay_head
        ):
            raise ValueError("prepared installation differs from the committed head")
    result = apply_as_owner(
        admin,
        configuration["ownerRole"],
        migration,
        artifact_digest=artifact_digest,
        approved=approved,
        head=None,
        replay_head=replay_head,
        people=people,
    )
    if result["status"] != "already-applied":
        store(
            admin,
            {
                "version": 1,
                "people": people,
                "installationSettings": settings,
                "bundle": bundle,
                "binding": binding,
                "reference": result["installationReference"],
            },
            login,
            person_roles=tuple(people.values()),
        )
    return str(result["headDigest"]), result["status"] != "already-applied"


def apply_as_owner(
    admin: Any,
    owner: str,
    migration: bytes,
    *,
    artifact_digest: str,
    approved: str,
    head: str | None,
    replay_head: str | None,
    people: dict[str, str],
) -> dict[str, Any]:
    admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(owner)))
    admin.execute("SET LOCAL search_path=pg_catalog")
    result = apply_prepared_table_migration(
        admin,
        migration,
        trusted_artifact_digest=artifact_digest,
        approved_digest=approved,
        expected_head=head,
        expected_replay_head=replay_head,
        person_roles=tuple(people.values()),
    )
    admin.execute("RESET ROLE")
    return result


def describe_upgrade(
    admin: Any, migration: bytes, *, artifact_digest: str
) -> dict[str, Any]:
    """What `apply_upgrade` would do with this artifact: the digest to approve, the head it
    must follow and the names it adds to and removes from the tolerated lists. Changes
    nothing, and does not check the database as the upgrade itself will."""
    digest = json.loads(migration)["plans"][-1]["digest"]
    selected = describe_prepared_table_migration(
        migration, trusted_artifact_digest=artifact_digest, approved_digest=digest
    )
    installed = read_installation(admin)
    if selected["fromBundleDigest"] != installed["bundle"]["bundleDigest"]:
        raise ValueError("prepared table migration differs from the installed head")
    return {
        "digest": digest,
        "head": installed["reference"]["headDigest"],
        "tolerated": accepted_change(installed["bundle"], selected["bundle"]),
    }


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
    configuration = check_binding(bundle, binding)
    with admin.transaction():
        lock_tables(admin)
        installed = read_installation(admin)
        if installed.get("installationSettings", {}).get("runtimeRole", login) != login:
            raise ValueError("prepared table upgrade must retain the runtime role")
        installed_head = installed["reference"]["headDigest"]
        replay = replay_head is not None and installed_head == replay_head
        expected_bundle = (
            bundle["bundleDigest"] if replay else selected["fromBundleDigest"]
        )
        if (
            expected_bundle != installed["bundle"]["bundleDigest"]
            or (installed_head != head and not replay)
            or (replay and installed["binding"] != binding)
        ):
            raise ValueError("prepared table migration differs from the installed head")
        accepted_change(installed["bundle"], bundle)
        result = apply_as_owner(
            admin,
            configuration["ownerRole"],
            migration,
            artifact_digest=artifact_digest,
            approved=approved,
            head=head,
            replay_head=replay_head,
            people=installed["people"],
        )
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
