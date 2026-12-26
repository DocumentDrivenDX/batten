from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from batten.hosting.local.artifacts import ArgumentParser, parse_json
from batten.lakebase import LakebaseCredentials, LakebaseError
from batten.umf_postgres.hosted import connect_once
from batten.umf_postgres.local.provision import create_login_role
from psycopg.conninfo import conninfo_to_dict

from ._deployment import Deployment
from ._documents import bounded, digest, user_id
from ._installation import Mode, Session, provisioning_session, record_release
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
MAX_ARTIFACT = 32 * 1024 * 1024


def provision_command(admitted: Deployment, args: argparse.Namespace) -> None:
    if admitted.data.tables:
        raise ValueError(
            "this deployment installs tables with tables-migrate --install"
        )
    session = provisioning_session(
        admitted,
        args,
        Mode.CHECK if args.check else Mode.INSTALL,
        provisioning_connection,
    )
    admin = session.connection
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
        record_release(session, [args.provision])


def _probe(connection: Any) -> str:
    try:
        with connection.connect() as db:
            db.execute("SELECT 1")
        return "ok"
    except (psycopg.Error, LakebaseError):
        return "failed"


def probe_command(argv: list[str], admit: Admit) -> int:
    parser = ArgumentParser(prog="batten-databricks lakebase-probe")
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
        default = _probe(connection_for(admitted.data, env, credentials=credentials))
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
            "ok-default" if default == "ok" else "ok-file" if file == "ok" else "failed"
        )
        print(json.dumps({"result": result, "default": default, "file": file}))
        return 0 if result != "failed" else 1
    except (KeyError, OSError, ValueError) as error:
        print(f"lakebase-probe refused: {error}")
        return 2


def admit_tables(args: argparse.Namespace, admit: Admit) -> Deployment:
    admitted = admit(args.bundle, args.deployment)
    if not admitted.data.tables:
        raise ValueError("deployment does not bind the TablePort provider")
    return admitted


def write_new(outputs: dict[Path, bytes]) -> None:
    made: list[Path] = []
    try:
        for path, raw in outputs.items():
            with path.open("xb") as stream:
                made.append(path)
                stream.write(raw)
    except OSError:
        for path in made:
            path.unlink()
        raise


def prepare_command(argv: list[str], admit: Admit) -> int:
    parser = ArgumentParser(prog="batten-databricks tables-prepare")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    for name in ("--configuration", "--prepared-migration", "--binding"):
        parser.add_argument(name, type=Path, required=True)
    parser.add_argument("--previous-model", type=Path)
    parser.add_argument("--previous-migration", type=Path)
    parser.add_argument("--migration-id")
    args = parser.parse_args(argv)
    previous = (args.previous_model, args.previous_migration, args.migration_id)
    try:
        from batten.umf_postgres.local.tables import prepare_install, prepare_upgrade

        source = admit_tables(args, admit).source
        if args.prepared_migration == args.binding:
            raise ValueError("the migration and the binding need a file each")
        configuration = parse_json(bounded(args.configuration).decode())
        if previous == (None, None, None):
            migration, binding, plan = prepare_install(source, configuration)
        elif None in previous:
            raise ValueError(
                "an upgrade needs --previous-model, --previous-migration and --migration-id"
            )
        else:
            migration, binding, plan = prepare_upgrade(
                source,
                configuration,
                bounded(args.previous_model, MAX_ARTIFACT),
                bounded(args.previous_migration, MAX_ARTIFACT),
                args.migration_id,
            )
        write_new({args.prepared_migration: migration, args.binding: binding})
    except (KeyError, OSError, ValueError, TypeError) as error:
        print(f"tables-prepare refused: {error}")
        return 2
    print(
        json.dumps({
            "artifact-sha256": digest(migration),
            "binding-sha256": digest(binding),
            "approve-digest": plan,
        })
    )
    return 0


def tables_arguments(parser: argparse.ArgumentParser) -> None:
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
    parser.add_argument("--add-person", metavar="LOGIN")
    parser.add_argument("--user-id")
    parser.add_argument("--group", action="append")
    parser.add_argument("--identity-key-file", type=Path)
    parser.add_argument("--identity-key-secret", metavar="SCOPE/KEY")
    parser.add_argument("--add-key", action="store_true")
    parser.add_argument("--remove-key", metavar="KEY_ID")
    prepared_arguments(parser)


def tables_command(argv: list[str], admit: Admit) -> int:
    parser = ArgumentParser(prog="batten-databricks tables-migrate")
    tables_arguments(parser)
    args = parser.parse_args(argv)
    try:
        admitted = admit_tables(args, admit)

        def session(mode: Mode) -> Session:
            return provisioning_session(admitted, args, mode, provisioning_connection)

        if args.add_key or args.remove_key is not None:
            session(Mode.RELEASE)
            return key_command(admitted.data, args)
        if args.add_person is not None:
            session(Mode.RELEASE)
            return add_person_command(admitted, args)
        return table_change(admitted.data, args, session)
    except (KeyError, OSError, ValueError, TypeError) as error:
        print(f"tables-migrate refused: {error}")
        return 2


Opened = Callable[[Mode], Session]


def table_change(data: DataBinding, args: argparse.Namespace, opened: Opened) -> int:
    if not args.install and (args.identity_key_file or args.identity_key_secret):
        raise ValueError("an identity key store goes with --install or --add-key")
    if args.user_id is not None or args.group:
        raise ValueError("--user-id and --group go with --add-person")
    if args.grant_batch:
        own = {"bundle", "deployment", "login", "grant_batch"}
        if any(v not in (None, False) for k, v in vars(args).items() if k not in own):
            raise ValueError("--grant-batch runs alone")
        opened(Mode.RELEASE)
        return grant_batch_command(data, args.login)
    if args.prepared_migration is not None:
        if args.plan:
            opened(Mode.CHECK)
            return prepared_plan(args, data)
        return prepared_migration(args, data, opened)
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
    opened(Mode.CHECK)
    return source_plan(args, data)


def source_plan(args: argparse.Namespace, data: DataBinding) -> int:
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


def add_person_command(admitted: Deployment, args: argparse.Namespace) -> int:
    from batten.umf_postgres.local.tables import add_person

    own = {"bundle", "deployment", "login", "add_person", "user_id", "group"}
    if any(v not in (None, False) for k, v in vars(args).items() if k not in own):
        raise ValueError("--add-person runs alone")
    if args.user_id is None:
        raise ValueError("--add-person needs --user-id")
    subject = f"user:{args.add_person.removeprefix('user:')}"
    entry = admitted.identities.get(subject)
    if entry is None and not admitted.admitting:
        raise ValueError("not_admissible: the login is not on the roster")
    if entry is not None and user_id(str(entry["id"])) != args.user_id:
        raise ValueError("not_admissible: the roster has another user id for the login")
    with connect_once(provisioning_dsn(admitted.data), autocommit=True) as db:
        try:
            done = add_person(db, subject, args.user_id, args.group or [], args.login)
        except psycopg.OperationalError:
            raise
        except psycopg.Error as error:
            raise ValueError(
                f"add_person_refused (SQLSTATE {error.sqlstate})"
            ) from None
    print(json.dumps(done))
    return 0


def key_command(data: DataBinding, args: argparse.Namespace) -> int:
    from batten.umf_postgres.local.tables import (
        add_identity_key,
        retire_identity_key,
    )

    own = {"bundle", "deployment", "login", "add_key", "remove_key"}
    if args.add_key:
        own |= {"identity_key_file", "identity_key_secret"}
    if (args.add_key and args.remove_key is not None) or any(
        v not in (None, False) for k, v in vars(args).items() if k not in own
    ):
        raise ValueError("--add-key and --remove-key each run alone")
    with connect_once(provisioning_dsn(data), autocommit=True) as db:
        try:
            if args.add_key:
                store = key_store(args.identity_key_file, args.identity_key_secret)
                if store is None:
                    raise ValueError(
                        "--add-key needs --identity-key-file or --identity-key-secret"
                    )
                done = add_identity_key(db, store)
            else:
                done = retire_identity_key(db, args.remove_key)
        except psycopg.OperationalError:
            raise
        except psycopg.Error as error:
            raise ValueError(
                f"key_change_refused (SQLSTATE {error.sqlstate})"
            ) from None
    print(json.dumps(done))
    return 0


def workspace_secrets() -> Any:
    from databricks.sdk import WorkspaceClient

    return WorkspaceClient().secrets


def key_store(file: Path | None, secret: str | None) -> Any:
    from batten.umf_postgres.local.tables import DatabricksKeyStore, FileKeyStore

    if file is not None and secret is not None:
        raise ValueError("name one identity key store: a file or a Databricks secret")
    if file is not None:
        return FileKeyStore(file)
    if secret is not None:
        return DatabricksKeyStore(secret, workspace_secrets)
    return None


def grant_batch_command(data: DataBinding, login: str) -> int:
    from batten.umf_postgres.local.tables import grant_batch

    with connect_once(provisioning_dsn(data), autocommit=True) as db:
        try:
            role = grant_batch(db, login)
        except psycopg.OperationalError:
            raise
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
    raw = bounded(path, MAX_ARTIFACT)
    if not raw or digest(raw) != expected:
        raise ValueError("prepared table artifact digest differs")
    return raw


def prepared_plan(args: argparse.Namespace, data: DataBinding) -> int:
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


def prepared_migration(
    args: argparse.Namespace, data: DataBinding, opened: Opened
) -> int:
    from batten.umf_postgres.local.tables import (
        apply_prepared_upgrade,
        install_prepared_tables,
        refuse_seed_sets,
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
    refuse_seed_sets(json.loads(migration)["plans"], args.approve_digest)
    binding = json.loads(read_pinned(args.binding, args.binding_sha256))
    pins = dict(
        artifact_digest=args.artifact_sha256,
        approved=args.approve_digest,
        login=args.login,
        replay_head=args.expected_replay_head,
    )
    marked = opened(Mode.INSTALL)
    with connect_once(provisioning_dsn(data), autocommit=True) as db:
        if args.install:
            try:
                done = install_prepared_tables(
                    db,
                    migration,
                    binding,
                    **pins,
                    people=roles["people"],
                    memberships=roles["memberships"],
                    adopt_roles=args.adopt_roles,
                    identity=key_store(
                        args.identity_key_file, args.identity_key_secret
                    ),
                )
            except psycopg.errors.DuplicateObject as error:
                if args.adopt_roles:
                    raise
                raise ValueError(
                    f"{str(error).splitlines()[0]}; if the roles are left from an "
                    "earlier installation in this cluster, repeat with --adopt-roles"
                ) from error
        else:
            done = {
                "head": apply_prepared_upgrade(
                    db, migration, binding, **pins, head=args.expected_head
                )
            }
    record_release(marked, [args.login])
    print(json.dumps(done))
    return 0


def provision_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--provision", metavar="RUNTIME_ROLE")
    parser.add_argument("--seed-fixtures", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--adopt-roles", action="store_true")
    parser.add_argument("--create-login-role", metavar="CLIENT_ID")


def data_commands(admit: Admit, operator: Admit) -> dict[str, Any]:
    """`lakebase-probe` connects as the App and checks the App's profile; the table
    commands check `operator`, the operator profile (ADR-025)."""
    return {
        "lakebase-probe": lambda argv: probe_command(argv, admit),
        "tables-prepare": lambda argv: prepare_command(argv, operator),
        "tables-migrate": lambda argv: tables_command(argv, operator),
    }
