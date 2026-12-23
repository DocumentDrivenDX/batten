"""Explicit fabricated local installation using the original UMF compiler/ledger."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import psycopg
from batten.umf_postgres.signing import shared_profile
from pgserver.postgres_server import get_server
from psycopg import sql
from umf_access.lifecycle import apply_table_migration
from umf_codegen import compile_table_deployment, compile_table_migration

from ._local_shared import keyed, prepare_login, shared_configuration
from .provision import act_as, provision_table_roles

JSON = dict[str, Any]
# What the pinned UMF and Weft table operations can carry. One field outside this set makes
# every command of the module fail, so the install refuses it before creating anything.
CARRIERS = frozenset({
    "integer",
    "decimal",
    "string",
    "boolean",
    "uuid",
    "bits128",
    "date",
    "timestamp",
    "localTimestamp",
})


def compile_model(model: Path, configuration: Any) -> tuple[JSON, JSON]:
    return compile_source(model.read_text(), configuration)


def compile_source(source: str, configuration: Any) -> tuple[JSON, JSON]:
    compiled = compile_table_deployment(source, configuration=configuration)
    if compiled["status"] != "compiled":
        raise ValueError("original UMF deployment compilation refused")
    bundle = compiled["bundle"]
    migration = compile_table_migration(
        migration_id="001", predecessor=None, previous_bundle=None, next_bundle=bundle
    )
    if migration["status"] != "compiled":
        raise ValueError("original UMF initial deployment plan refused")
    return bundle, migration["plan"]


def raw_binding(bundle: JSON) -> JSON:
    """The read binding UMF expects beside the bundle, one entry per declared table."""
    model = json.loads(bundle["source"]["utf8"])
    if len(model["modules"]) != 1:
        raise ValueError("local installation slice requires one declared module")
    module = model["modules"][0]
    elements = {e["id"]: e for e in module["elements"]}
    return {
        "version": "umf.raw-read-binding/0.1",
        "schema": bundle["configuration"]["schema"],
        "modelJson": bundle["source"]["utf8"],
        "modelSha256": bundle["sourceDigest"],
        "tables": [
            _table_binding(module["namespace"], elements, table)
            for table in module["extensions"]["umf.tables"]["tables"]
        ],
        "relationships": [],
        "nativeLifecycle": {
            "version": "umf.table-lifecycle/0.1",
            "module": module["id"],
            "configurationDigest": bundle["configurationDigest"],
            "deploymentDigest": bundle["bundleDigest"],
        },
    }


def _table_binding(namespace: str, elements: JSON, table: JSON) -> JSON:
    record = elements[table["record"]["element"]]
    primary = next(key for key in record["keys"] if key.get("primary"))
    columns = [(elements[c["field"]["element"]], c["name"]) for c in table["columns"]]
    for field, _ in columns:
        if field["scalarType"] not in CARRIERS:
            raise ValueError(
                f"table operations cannot carry {field['scalarType']} field {field['id']}"
            )
    return {
        "logical": [namespace, record["name"]],
        "native": table["name"],
        "key": [elements[ref["element"]]["name"] for ref in primary["fields"]],
        "columns": [
            {
                "logical": field["name"],
                "native": native,
                "carrier": field["scalarType"],
                "nullable": field["nullability"] != "required",
            }
            for field, native in columns
        ],
    }


def install(
    admin: Any,
    model: Path,
    configuration: JSON,
    people: dict[str, str],
    memberships: dict[str, list[str]],
    *,
    adopt_roles: bool = False,
    login: str | None = None,
    after: Any = None,
) -> JSON:
    """Create the roles and the schema and apply migration 001 on an autocommit connection
    to an empty database, in one transaction: a refused install leaves nothing behind. `login` (a hosted runtime role) may `SET ROLE` to each person
    role but inherits nothing. `after(admin, metadata)` runs in the same transaction. On the
    shared profile nobody is named, and the configuration's host login is created for it."""
    bundle, plan = compile_model(model, configuration)
    binding = raw_binding(bundle)
    if admin.info.server_version // 10000 != 18:
        raise ValueError("PostgreSQL 18 required")
    configuration = bundle["configuration"]
    shared = shared_profile(configuration)
    if shared and (people or memberships or login is not None):
        raise ValueError("a shared installation names no people and no other login")
    with admin.transaction():
        provision_table_roles(
            admin, configuration, people, memberships, adopt=adopt_roles
        )
        if shared:
            prepare_login(admin, configuration)
        admin.execute(
            sql.SQL("SET LOCAL ROLE {}").format(
                sql.Identifier(configuration["ownerRole"])
            )
        )
        admin.execute("SET LOCAL search_path=pg_catalog")
        installed = apply_table_migration(
            admin,
            plan,
            approved_digest=plan["digest"],
            expected_head=None,
            person_roles=tuple(people.values()),
        )
        admin.execute("RESET ROLE")
        metadata = {
            "version": 1,
            "people": people,
            "bundle": bundle,
            "reference": installed["installationReference"],
            "binding": binding,
        }
        if login is not None:
            for person in people.values():
                act_as(admin, person, login)
        if after is not None:
            after(admin, metadata)
    return metadata


def initialize(
    data: Path,
    model: Path,
    configuration: JSON,
    people: dict[str, str],
    memberships: dict[str, list[str]],
    *,
    shared: bool = False,
) -> None:
    """A new data directory, or nothing. `shared` installs on UMF's shared profile, naming
    nobody (SD-035 3.8); without it a configuration that names that profile is refused."""
    if data.exists():
        raise ValueError(
            "local data directory already exists; no implicit adoption/reset"
        )
    if shared:
        configuration, people, memberships = shared_configuration(configuration), {}, {}
    elif shared_profile(configuration):
        raise ValueError(
            "the configuration names the shared profile; initialize it shared"
        )
    data.mkdir(parents=True, mode=0o700)
    try:
        server = get_server(data / "pgdata", cleanup_mode="stop")
        try:
            with psycopg.connect(server.get_uri(), autocommit=True) as admin:
                metadata = install(
                    admin,
                    model,
                    configuration,
                    people,
                    memberships,
                    after=keyed(data) if shared else None,
                )
            (data / "deployment.json").write_text(json.dumps(metadata))
            fd = os.open(
                data / "host-material.bin", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(fd, "wb") as stream:
                stream.write(os.urandom(64))
        finally:
            server.cleanup()
    except BaseException:
        shutil.rmtree(data)
        raise
