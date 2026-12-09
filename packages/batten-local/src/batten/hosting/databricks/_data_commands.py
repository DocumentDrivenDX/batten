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
from batten.umf_postgres.local.provision import create_login_role
from psycopg.conninfo import conninfo_to_dict

from ._deployment import Deployment
from ._relational import connection_for, environment, provisioning_dsn
from ._stage import stage
from ._stores import provision_stores

Admit = Callable[[Path, Path], Deployment]


def provision_command(admitted: Deployment, args: argparse.Namespace) -> None:
    """`--provision ROLE [--check] [--adopt-roles] [--create-login-role CLIENT_ID]`."""
    if admitted.data.tables:
        raise ValueError(
            "this deployment installs tables with tables-migrate --install"
        )
    admin = provisioning_dsn()
    if args.create_login_role:
        if admitted.data.pin is None:
            raise ValueError("--create-login-role applies to Lakebase only")
        with psycopg.connect(admin, connect_timeout=10) as db:
            create_login_role(
                db, args.create_login_role, str(conninfo_to_dict(admin)["dbname"])
            )
    with stage(admitted, "") as (provider, _):
        if args.check:
            print(json.dumps(provider.check(admin, args.provision), sort_keys=True))
            return
        provider.provision(
            admin, args.provision, seed=args.seed_fixtures, adopt_roles=args.adopt_roles
        )
    if admitted.stores is not None:
        asyncio.run(provision_stores(admitted, admin, [args.provision]))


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
    """`tables-migrate BUNDLE DEPLOYMENT --config FILE --login ROLE --install` installs;
    `--previous-model P --migration-id ID --plan` prints the plan; adding
    `--approve-digest D --expected-head H` applies it. `FILE` holds `model`, `configuration`,
    `people` and `memberships`."""
    from batten.umf_postgres.local.tables import (
        apply_upgrade,
        install_tables,
        plan_upgrade,
    )

    parser = argparse.ArgumentParser(prog="batten-databricks tables-migrate")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--login", required=True)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--adopt-roles", action="store_true")
    parser.add_argument("--previous-model", type=Path)
    parser.add_argument("--migration-id")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--approve-digest")
    parser.add_argument("--expected-head")
    args = parser.parse_args(argv)
    try:
        if not admit(args.bundle, args.deployment).data.tables:
            raise ValueError("deployment does not bind the TablePort provider")
        config = json.loads(args.config.read_text())
        admin = provisioning_dsn()
        with psycopg.connect(admin, autocommit=True, connect_timeout=10) as db:
            model = Path(config["model"])
            if args.install:
                done = install_tables(
                    db,
                    model,
                    config["configuration"],
                    config["people"],
                    config["memberships"],
                    args.login,
                    adopt_roles=args.adopt_roles,
                )
                print(json.dumps({"head": done["reference"]["headDigest"]}))
                return 0
            plan, new, head = plan_upgrade(
                db, args.previous_model, model, args.migration_id or ""
            )
            if args.plan or args.approve_digest is None:
                print(json.dumps({"digest": plan["digest"], "head": head}))
                return 0
            if args.expected_head != head:
                raise ValueError("expected head differs from the installed head")
            done = apply_upgrade(db, plan, new, args.approve_digest, head, args.login)
            print(json.dumps({"head": done["reference"]["headDigest"]}))
            return 0
    except (KeyError, OSError, ValueError, TypeError) as error:
        print(f"tables-migrate refused: {error}")
        return 2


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
