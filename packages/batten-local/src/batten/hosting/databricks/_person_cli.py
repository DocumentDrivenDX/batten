"""`batten-databricks person-release BUNDLE DEPLOYMENT LOGIN`: what an operator does when a login
passes to another person, or when the same person comes back with a new workspace user id.

Without `--user-id` it only prints the pin. With it, it deletes the pin if the id is the pinned
one, so nobody releases a login they did not look at. Run it as the provisioning identity: the
App's own login may not delete a pin. Remove what the old person was given first: the next person
in an admitting group who signs in with the login gets the pin, and what was left."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path

from batten.postgres.identity import pinned, release

from ._deployment import Deployment
from ._documents import identity_form
from ._relational import provisioning_connection


async def _run(
    deployment: Deployment, login: str, user_id: str | None
) -> dict[str, object]:
    plan = deployment.stores
    if plan is None or "identity" not in plan.components:
        raise ValueError("the stores binding does not list identity")
    subject = f"user:{login.removeprefix('user:')}"
    if not identity_form(subject, "0@0"):
        raise ValueError("expected a login, such as ana@example.com")
    admin = provisioning_connection(deployment.data)
    where = (admin.conninfo, plan.schema, deployment.artifact.id, subject)
    found = await pinned(*where, password=admin.async_password)
    if found is None:
        raise ValueError("no pin for this login")
    times = {"first": found.first_admitted, "last": found.last_admitted}
    shown: dict[str, object] = {
        "subject": subject,
        "user_id": found.user_id,
        **{
            f"{name}_admitted": None if at is None else at.isoformat()
            for name, at in times.items()
        },
    }
    if user_id is None:
        return {**shown, "status": "pinned"}
    if user_id != found.user_id or not await release(
        *where, user_id, password=admin.async_password
    ):
        raise ValueError("the login is pinned to another user id")
    return {**shown, "status": "released"}


def person_release_command(
    argv: list[str], admit: Callable[[Path, Path], Deployment]
) -> int:
    parser = argparse.ArgumentParser(prog="batten-databricks person-release")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("login")
    parser.add_argument(
        "--user-id", metavar="ID", help="the pinned user id; deletes the pin"
    )
    args = parser.parse_args(argv)
    try:
        found = asyncio.run(
            _run(admit(args.bundle, args.deployment), args.login, args.user_id)
        )
        print(json.dumps(found, sort_keys=True))
        return 0
    except (KeyError, OSError, ValueError) as error:
        print(f"person-release refused: {error}", file=sys.stderr)
        return 2
