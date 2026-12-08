"""The permission approval app on Databricks Apps: its own app, sharing the ledger.

An application whose required permissions are pending cannot start, so approval cannot live in
that application. This app opens the same ledger (`BATTEN_DATABASE_URL`, `BATTEN_LEDGER_KEY`,
the store schema) and lets operator-approved people decide. Who may approve, and with which
roles, is a static table in a file the operator pins by SHA-256 (`BATTEN_APPROVERS_SHA256`):

    {"approvers": {"user:ana@example.com": {"id": "<forwarded user id>", "roles": ["operator"]}}}

A person is known by the headers Databricks Apps forwards, checked against that table; with
`BATTEN_IDENTITY_VERIFICATION=token` the forwarded token must also belong to that person.
Roles never come from headers or groups. The ledger's own policy rules apply."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import sys
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import uvicorn
from batten.asgi.approval import Identify, StaticRoles, approval_app
from batten.hosting.local.artifacts import LocalObservations, parse_json
from batten.permissions import Ledger, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import COMPONENT, LedgerKeys, PostgresEventStore
from batten.umf_postgres.local.hosted_worker import require_tls_dsn
from starlette.applications import Starlette
from starlette.requests import Request

from ._stores import ledger_key
from .identity import DatabricksIdentities, ForwardedPeople, TokenVerifier, WorkspaceMe

ROLE = re.compile(r"operator|secret-owner|owner:[a-z][a-z0-9-]*/[a-z][a-z0-9-]*/[^\s]*")
LEDGER = re.compile(r"[a-z][a-z0-9-]{0,40}")


class Approvers:
    """The operator's table: subject to forwarded user id and roles."""

    def __init__(self, table: Mapping[str, Mapping[str, object]]) -> None:
        for subject, entry in table.items():
            roles = entry.get("roles")
            if (
                not subject.startswith("user:")
                or set(entry) != {"id", "roles"}
                or not isinstance(entry["id"], str)
                or not isinstance(roles, list)
                or not roles
                or not all(isinstance(r, str) and ROLE.fullmatch(r) for r in roles)
            ):
                raise ValueError("approvers: invalid entry")
        self.people = table
        self.roles = StaticRoles({
            s: cast(list[str], e["roles"]) for s, e in table.items()
        })


def load_approvers(path: Path, sha256: str) -> Approvers:
    """Read the table only if it is the file the operator pinned."""
    raw = path.read_bytes()
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), sha256.strip().lower()):
        raise ValueError("approvers file differs from BATTEN_APPROVERS_SHA256")
    value = parse_json(raw.decode())
    if not isinstance(value, dict) or set(value) != {"approvers"}:
        raise ValueError("approvers: expected an approvers object")
    table = value["approvers"]
    if not isinstance(table, dict) or not table:
        raise ValueError("approvers: none declared")
    return Approvers(cast(dict[str, dict[str, object]], table))


def forwarded_identify(
    approvers: Approvers, hostname: str, verifier: TokenVerifier | None = None
) -> Identify:
    """The forwarded person from the table, or None. The proxy's host header must be this
    app's; with a verifier, the forwarded token must belong to that person."""
    people = ForwardedPeople(approvers.people)

    async def identify(request: Request) -> str | None:
        found = people.resolve(request)
        if found is None or request.headers.getlist("x-forwarded-host") != [hostname]:
            return None
        if verifier is not None:
            token = DatabricksIdentities.token_of(request)
            who = None if token is None else await verifier(token)
            entry = approvers.people[found.subject]
            email = found.subject.removeprefix("user:")
            if (
                who is None
                or not hmac.compare_digest(who[1].encode(), email.encode())
                or who[0] != str(entry["id"]).split("@")[0]
            ):
                return None
        return found.subject

    return identify


def create_approval_app(
    approvers: Approvers,
    dsn: str,
    origin: str,
    audit: Path,
    keys: LedgerKeys,
    *,
    schema: str = "batten_store",
    ledger: str = "default",
    verifier: TokenVerifier | None = None,
) -> Starlette:
    """The deployed approval app. It refuses to build for a non-canonical origin and refuses to
    serve until the ledger's migration is installed; it never migrates."""
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or origin != f"https://{url.hostname}":
        raise ValueError("expected canonical Databricks Apps HTTPS origin")
    if LEDGER.fullmatch(ledger) is None:
        raise ValueError("invalid ledger name")
    source = ConnectionSource(SourceSettings(conninfo=dsn, schema=schema))
    log = LocalObservations(audit, "batten-approval", timeout_ms=30_000)
    store = PostgresEventStore(source, ledger, keys=keys)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None, None]:
        audit.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            await source.prepare([COMPONENT])
            yield
        finally:
            await log.aclose()
            await source.aclose()

    return approval_app(
        Ledger(store, Policy()),
        forwarded_identify(approvers, cast(str, url.hostname), verifier),
        approvers.roles,
        origin,
        log,
        lifespan=lifespan,
    )


def main() -> None:
    try:
        host = os.environ["DATABRICKS_HOST"].removeprefix("https://").rstrip("/")
        mode = os.environ["BATTEN_IDENTITY_VERIFICATION"]
        if mode not in {"headers", "token"}:
            raise ValueError("BATTEN_IDENTITY_VERIFICATION must be headers or token")
        app = create_approval_app(
            load_approvers(
                Path(os.environ["BATTEN_APPROVERS_FILE"]),
                os.environ["BATTEN_APPROVERS_SHA256"],
            ),
            require_tls_dsn(os.environ["BATTEN_DATABASE_URL"]),
            os.environ["BATTEN_APP_ORIGIN"],
            Path(os.environ["BATTEN_AUDIT_DIRECTORY"]),
            LedgerKeys(ledger_key(os.environ["BATTEN_LEDGER_KEY"])),
            schema=os.environ["BATTEN_STORE_SCHEMA"],
            verifier=WorkspaceMe(host) if mode == "token" else None,
        )
        port = int(os.environ["DATABRICKS_APP_PORT"])
    except (KeyError, OSError, ValueError) as error:
        sys.exit(f"approval app refused: {error}")
    uvicorn.run(app, host="0.0.0.0", port=port, proxy_headers=False, access_log=False)


__all__ = [
    "Approvers",
    "create_approval_app",
    "forwarded_identify",
    "load_approvers",
    "main",
]

if __name__ == "__main__":
    main()
