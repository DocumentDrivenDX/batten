"""`batten-databricks readmit BUNDLE DEPLOYMENT --login ROLE`: pin a new release of a prepared
worker on the database of the one before it, when its tables are unchanged (SD-024).

Run it as the provisioning identity, before the new release is deployed. With `--withdraw`, run
after, it takes away the rights the new release does not need."""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path

from batten.hosting.local.artifacts import ArgumentParser, prepare_release
from batten.umf_postgres.local.hosted_worker import Installed
from batten.umf_postgres.local.install_plan import INSTALL_PLAN, read_install_plan
from batten.umf_postgres.local.prepared import tables_digest

from ._deployment import MAX_ARCHIVE, Deployment, descriptor
from ._documents import bounded, digest, pin
from ._relational import provisioning_connection
from ._stage import stage


def installed_release(bundle: Path, deployment: Path, approved: str) -> Installed:
    """The tables an older release installed, by the chain of digests its approved environment
    starts. It is not admitted as a deployment: its host document pins the packages it was
    built with, which an upgraded Batten always refuses."""
    raw, env = descriptor(deployment, "environment")
    if digest(raw) != approved:
        raise ValueError("the installed environment's approval digest differs")
    app_raw, app = descriptor(deployment, "application")
    if env.get("application") != {
        **pin(app["id"], app_raw),
        "version": app["version"],
    }:
        raise ValueError("the installed deployment document pins differ")
    archive = bounded(bundle, MAX_ARCHIVE)
    plan = bounded(deployment / INSTALL_PLAN, MAX_ARCHIVE)
    artifacts = app.get("artifacts")
    if not isinstance(artifacts, list) or any(
        wanted not in artifacts
        for wanted in (pin("bundle", archive), pin(INSTALL_PLAN, plan))
    ):
        raise ValueError("the installed release's artifact pins differ")
    command = prepare_release(archive)[1]
    statements = read_install_plan(command, plan)
    return Installed(command.digest, tables_digest(statements), statements)


def _arguments(argv: list[str]) -> Namespace:
    parser = ArgumentParser(prog="batten-databricks readmit")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--login", required=True, metavar="ROLE")
    parser.add_argument(
        "--check", action="store_true", help="run every step, then roll back"
    )
    step = parser.add_mutually_exclusive_group()
    step.add_argument(
        "--installed",
        nargs=3,
        metavar=("BUNDLE", "DEPLOYMENT", "SHA256"),
        help="the pinned release and the approved digest of its environment document",
    )
    step.add_argument(
        "--withdraw",
        action="store_true",
        help="take away the rights this release does not need; run it only after the deploy,"
        " since the release still serving may need them",
    )
    return parser.parse_args(argv)


def readmit_command(argv: list[str], admit: Callable[[Path, Path], Deployment]) -> int:
    args = _arguments(argv)
    try:
        admitted = admit(args.bundle, args.deployment)
        if admitted.data.tables:
            raise ValueError(
                "not_prepared: this deployment upgrades with tables-migrate"
            )
        installed = None
        if args.installed:
            bundle, deployment, approved = args.installed
            installed = installed_release(Path(bundle), Path(deployment), approved)
        admin = provisioning_connection(admitted.data)
        stores = admitted.stores
        with stage(admitted, "") as (provider, _):
            found = provider.pin_release(
                admin.fresh_dsn(),
                args.login,
                installed=installed,
                audit=stores is not None and "audit" in stores.components,
                withdraw=args.withdraw,
                check=args.check,
            )
        print(json.dumps(found, sort_keys=True))
        return 0
    except (KeyError, OSError, ValueError) as error:
        print(f"readmit refused: {error}", file=sys.stderr)
        return 2
