"""Operator commands for the application's database: provisioning, the TLS probe and the
UMF tables install and upgrade. Each runs with the operator's provisioning credentials,
never at app startup."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from batten.lakebase import LakebaseCredentials, LakebaseError
from batten.umf_postgres.hosted import connect_once
from batten.umf_postgres.local.provision import create_login_role
from psycopg.conninfo import conninfo_to_dict

from ._deployment import Deployment
from ._relational import (
    DataBinding,
    connection_for,
    environment,
    provisioning_connection,
    provisioning_dsn,
)
from ._stage import stage
from ._stores import provision_stores

Admit = Callable[[Path, Path], Deployment]


def provision_command(admitted: Deployment, args: argparse.Namespace) -> None:
    """`--provision ROLE [--check] [--adopt-roles] [--create-login-role CLIENT_ID]`: every
    schema of the deployment in one order, as the provisioning identity. First the login
    role, then the application's schema, then the stores schema, then the link between the
    two. It stops at the first refusal. Each step asks for a password when it connects."""
    if admitted.data.tables:
        raise ValueError(
            "this deployment installs tables with tables-migrate --install"
        )
    admin = provisioning_connection(admitted.data)
    if args.create_login_role:
        if admitted.data.pin is None:
            raise ValueError("--create-login-role applies to Lakebase only")
        with admin.connect() as db:
            create_login_role(
                db,
                args.create_login_role,
                str(conninfo_to_dict(admin.conninfo)["dbname"]),
            )
    with stage(admitted, "") as (provider, _):
        if args.check:
            print(
                json.dumps(
                    provider.check(admin.fresh_dsn(), args.provision), sort_keys=True
                )
            )
            return
        provider.provision(
            admin.fresh_dsn(),
            args.provision,
            seed=args.seed_fixtures,
            adopt_roles=args.adopt_roles,
        )
        if admitted.stores is not None:
            asyncio.run(provision_stores(admitted, admin, [args.provision]))
            provider.link_outbox(admin.fresh_dsn())


def _probe(connection: Any) -> str:
    try:
        with connection.connect() as db:
            db.execute("SELECT 1")
        return "ok"
    except (psycopg.Error, LakebaseError):
        return "failed"


def probe_command(argv: list[str], admit: Admit) -> int:
    """`lakebase-probe BUNDLE DEPLOYMENT`: does `verify-full` verify against the system trust
    store, or against `BATTEN_LAKEBASE_CA_FILE`? Codes only."""
    parser = argparse.ArgumentParser(prog="batten-databricks lakebase-probe")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    args = parser.parse_args(argv)
    try:
        admitted = admit(args.bundle, args.deployment)
        if admitted.data.pin is None:
            raise ValueError("deployment does not bind Lakebase")
        credentials = LakebaseCredentials(admitted.data.pin.endpoint)
        env = environment()
        authority = env.pop("BATTEN_LAKEBASE_CA_FILE", None)
        system = _probe(connection_for(admitted.data, env, credentials=credentials))
        file = (
            "unset"
            if not authority
            else _probe(
                connection_for(
                    admitted.data,
                    {**env, "BATTEN_LAKEBASE_CA_FILE": authority},
                    credentials=credentials,
                )
            )
        )
        result = (
            "ok-system" if system == "ok" else "ok-file" if file == "ok" else "failed"
        )
        print(json.dumps({"result": result, "system": system, "file": file}))
        return 0 if result != "failed" else 1
    except (KeyError, OSError, ValueError) as error:
        print(f"lakebase-probe refused: {error}")
        return 2


def tables_command(argv: list[str], admit: Admit) -> int:
    """Install or upgrade from prepared artifacts, or inspect a source plan."""
    parser = argparse.ArgumentParser(prog="batten-databricks tables-migrate")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--login", required=True)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--grant-batch", action="store_true")
    parser.add_argument("--adopt-roles", action="store_true")
    parser.add_argument("--previous-model", type=Path)
    parser.add_argument("--migration-id")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--approve-digest")
    parser.add_argument("--expected-head")
    prepared_arguments(parser)
    args = parser.parse_args(argv)
    try:
        data = admit(args.bundle, args.deployment).data
        if not data.tables:
            raise ValueError("deployment does not bind the TablePort provider")
        if args.grant_batch:
            own = {"bundle", "deployment", "login", "grant_batch"}
            if any(
                v not in (None, False) for k, v in vars(args).items() if k not in own
            ):
                raise ValueError("--grant-batch runs alone")
            return grant_batch_command(data, args.login)
        if args.prepared_migration is not None:
            run = prepared_plan if args.plan else prepared_migration
            return run(args, data)
        if (
            args.install
            or args.approve_digest is not None
            or args.expected_head is not None
        ):
            raise ValueError(
                "table installation and forward application require --prepared-migration"
            )
        if args.config is None:
            raise ValueError("source planning requires --config")
        return source_plan(args, data)
    except (KeyError, OSError, ValueError, TypeError) as error:
        print(f"tables-migrate refused: {error}")
        return 2


def source_plan(args: argparse.Namespace, data: DataBinding) -> int:
    """The plan from the installed model to the one `--config` names. Changes nothing."""
    from batten.umf_postgres.local.tables import plan_upgrade, tolerated_change

    config = json.loads(args.config.read_text())
    with connect_once(provisioning_dsn(data), autocommit=True) as db:
        plan, _, head = plan_upgrade(
            db,
            args.previous_model,
            Path(config["model"]),
            args.migration_id or "",
            config.get("configuration"),
        )
    tolerated = tolerated_change(
        plan["previous"]["configuration"], plan["next"]["configuration"]
    )
    print(json.dumps({"digest": plan["digest"], "head": head, "tolerated": tolerated}))
    return 0


def grant_batch_command(data: DataBinding, login: str) -> int:
    """Let the runtime login act as the installed batch role. Safe to repeat. The server's
    text for a refused grant names roles, so only its SQLSTATE is shown."""
    from batten.umf_postgres.local.tables import grant_batch

    with connect_once(provisioning_dsn(data), autocommit=True) as db:
        try:
            role = grant_batch(db, login)
        except psycopg.OperationalError:
            raise  # the command's own handler says the database was lost
        except psycopg.Error as error:
            raise ValueError(
                f"batch_grant_refused (SQLSTATE {error.sqlstate})"
            ) from None
    print(json.dumps({"granted": role}))
    return 0


def prepared_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--prepared-migration", type=Path)
    parser.add_argument("--artifact-sha256")
    parser.add_argument("--binding", type=Path)
    parser.add_argument("--binding-sha256")
    parser.add_argument("--expected-replay-head")
    parser.add_argument("--config-sha256")


def read_pinned(path: Path, expected: str) -> bytes:
    from ._documents import bounded, digest

    raw = bounded(path, 32 * 1024 * 1024)
    if not raw or digest(raw) != expected:
        raise ValueError("prepared table artifact digest differs")
    return raw


def refuse_seed_sets(migration: bytes, approved: str) -> None:
    """UMF's prepared path runs no seed rows and says only that an effect is unsupported. Every
    other fault of the artifact is left to UMF."""
    for plan in json.loads(migration)["plans"]:
        seeds = plan["seedExecution"]
        if plan["digest"] == approved and isinstance(seeds, dict):
            raise ValueError(
                f"the model has seed rows, which a prepared migration cannot install: "
                f"{', '.join(seeds['sets'])}. Prepare it from a model without seed sets and "
                "add the rows through the application's operations"
            )


def prepared_plan(args: argparse.Namespace, data: DataBinding) -> int:
    """`--plan` with a prepared upgrade: what approving it means. Changes nothing."""
    from batten.umf_postgres.local.tables import describe_prepared_upgrade

    own = {"bundle", "deployment", "login", "plan"}
    own |= {"prepared_migration", "artifact_sha256"}
    if not args.artifact_sha256 or any(
        v not in (None, False) for k, v in vars(args).items() if k not in own
    ):
        raise ValueError("a prepared plan takes the artifact and its digest only")
    migration = read_pinned(args.prepared_migration, args.artifact_sha256)
    with connect_once(provisioning_dsn(data), autocommit=True) as db:
        shown = describe_prepared_upgrade(
            db, migration, artifact_digest=args.artifact_sha256
        )
    print(json.dumps(shown))
    return 0


def prepared_migration(args: argparse.Namespace, data: DataBinding) -> int:
    from batten.umf_postgres.local.tables import (
        apply_prepared_upgrade,
        install_prepared_tables,
    )

    if (
        args.previous_model is not None
        or args.migration_id is not None
        or not all((
            args.artifact_sha256,
            args.binding,
            args.binding_sha256,
            args.approve_digest,
        ))
    ):
        raise ValueError(
            "prepared migration requires its artifact, binding, and approved digest"
        )
    if args.install:
        if args.expected_head is not None or not (args.config and args.config_sha256):
            raise ValueError("prepared installation requires pinned role settings")
        roles = json.loads(read_pinned(args.config, args.config_sha256))
        if set(roles) != {"people", "memberships"}:
            raise ValueError("prepared role settings require people and memberships")
    elif (
        not args.expected_head or args.config or args.config_sha256 or args.adopt_roles
    ):
        raise ValueError("prepared upgrade requires an expected predecessor head")
    migration = read_pinned(args.prepared_migration, args.artifact_sha256)
    refuse_seed_sets(migration, args.approve_digest)
    binding = json.loads(read_pinned(args.binding, args.binding_sha256))
    pins = dict(
        artifact_digest=args.artifact_sha256,
        approved=args.approve_digest,
        login=args.login,
        replay_head=args.expected_replay_head,
    )
    with connect_once(provisioning_dsn(data), autocommit=True) as db:
        if args.install:
            head = install_prepared_tables(
                db,
                migration,
                binding,
                **pins,
                people=roles["people"],
                memberships=roles["memberships"],
                adopt_roles=args.adopt_roles,
            )
        else:
            head = apply_prepared_upgrade(
                db, migration, binding, **pins, head=args.expected_head
            )
    print(json.dumps({"head": head}))
    return 0


def provision_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--provision", metavar="RUNTIME_ROLE")
    parser.add_argument("--seed-fixtures", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--adopt-roles", action="store_true")
    parser.add_argument("--create-login-role", metavar="CLIENT_ID")


def data_commands(admit: Any) -> dict[str, Any]:
    return {
        "lakebase-probe": lambda argv: probe_command(argv, admit),
        "tables-migrate": lambda argv: tables_command(argv, admit),
    }
