from __future__ import annotations

import hashlib
import hmac
import os
import re
import sys
from collections.abc import AsyncGenerator, Iterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from batten.asgi.approval import Identify, StaticRoles, approval_app
from batten.contracts import Actor
from batten.hosting.local.artifacts import LocalObservations, parse_json
from batten.hosting.sources import SignedIn
from batten.lakebase import LakebasePin
from batten.permissions import Ledger, Policy, fold_principal, principal_problem
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import COMPONENT, LedgerKeys, PostgresEventStore
from batten.umf_postgres.hosted import HostedConnection, connected
from starlette.applications import Starlette
from starlette.requests import Request

from ._admission import rostered
from ._apps_headers import AppsHeaders, apps_token, forwarded_host
from ._relational import PREPARED_LAKEBASE, DataBinding, connection_for, lakebase_pin
from ._server import serve
from ._stores import ledger_key
from ._workspace_me import Verified
from .identity import TokenVerifier, WorkspaceMe

ROLE = re.compile(r"operator|secret-owner|owner:[a-z][a-z0-9-]*/[a-z][a-z0-9-]*/[^\s]*")
LEDGER = re.compile(r"[a-z][a-z0-9-]{0,40}")


class FoldedTable(Mapping[str, Mapping[str, object]]):
    def __init__(self, table: Mapping[str, Mapping[str, object]]) -> None:
        self._table = table
        self._keys = {fold_principal(subject): subject for subject in table}

    def __getitem__(self, subject: str) -> Mapping[str, object]:
        return self._table[self._keys[fold_principal(subject)]]

    def key(self, subject: str) -> str | None:
        return self._keys.get(fold_principal(subject))

    def __iter__(self) -> Iterator[str]:
        return iter(self._table)

    def __len__(self) -> int:
        return len(self._table)


class Approvers:
    def __init__(
        self,
        table: Mapping[str, Mapping[str, object]],
        pin: LakebasePin | None = None,
    ) -> None:
        for subject, entry in table.items():
            roles = entry.get("roles")
            problem = principal_problem(subject)
            if problem is not None:
                raise ValueError(f"approvers: the key {subject!r} {problem}")
            if (
                set(entry) != {"id", "roles"}
                or not isinstance(entry["id"], str)
                or not isinstance(roles, list)
                or not roles
                or not all(isinstance(r, str) and ROLE.fullmatch(r) for r in roles)
            ):
                raise ValueError(f"approvers: invalid entry for {subject!r}")
        seen: dict[str, str] = {}
        for subject in table:
            other = seen.setdefault(fold_principal(subject), subject)
            if other != subject:
                raise ValueError(
                    f"approvers: {other!r} and {subject!r} are one person, listed twice"
                )
        self.people, self.pin = FoldedTable(table), pin
        self.roles = StaticRoles({
            s: cast(list[str], e["roles"]) for s, e in table.items()
        })


def load_approvers(path: Path, sha256: str) -> Approvers:
    raw = path.read_bytes()
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), sha256.strip().lower()):
        raise ValueError("approvers file differs from BATTEN_APPROVERS_SHA256")
    value = parse_json(raw.decode())
    if not isinstance(value, dict) or set(value) - {"lakebase"} != {"approvers"}:
        raise ValueError("approvers: expected an approvers object")
    table = value["approvers"]
    if not isinstance(table, dict) or not table:
        raise ValueError("approvers: none declared")
    pin = lakebase_pin(value["lakebase"]) if "lakebase" in value else None
    return Approvers(cast(dict[str, dict[str, object]], table), pin)


def database_of(approvers: Approvers) -> HostedConnection:
    pin = approvers.pin
    return connection_for(
        DataBinding() if pin is None else DataBinding(PREPARED_LAKEBASE, pin)
    )


def verified_approver(
    approvers: Approvers, subject: str, who: Verified | None
) -> str | None:
    key = approvers.people.key(subject)
    if key is None or who is None:
        return None
    entry = approvers.people[key]
    email = subject.removeprefix("user:")
    if not hmac.compare_digest(who[1].encode(), email.encode()):
        return None
    if who[0] != str(entry["id"]).split("@")[0]:
        return None
    return key


def forwarded_identify(
    approvers: Approvers, hostname: str, verifier: TokenVerifier | None = None
) -> Identify:
    source = AppsHeaders()

    async def identify(request: Request) -> str | None:
        signed = await source.identify(request)
        found = (
            rostered(approvers.people, signed) if isinstance(signed, SignedIn) else None
        )
        if not isinstance(found, Actor) or forwarded_host(request) != [hostname]:
            return None
        if verifier is not None:
            token = apps_token(request)
            who = None if token is None else await verifier(token)
            if verified_approver(approvers, found.subject, who) is None:
                return None
        return found.subject

    return identify


def create_approval_app(
    approvers: Approvers,
    database: HostedConnection | str,
    origin: str,
    audit: Path,
    keys: LedgerKeys,
    *,
    schema: str = "batten_store",
    ledger: str = "default",
    verifier: TokenVerifier | None = None,
) -> Starlette:
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or origin != f"https://{url.hostname}":
        raise ValueError("expected canonical Databricks Apps HTTPS origin")
    if LEDGER.fullmatch(ledger) is None:
        raise ValueError("invalid ledger name")
    hosted = connected(database)
    source = ConnectionSource(
        SourceSettings(conninfo=hosted.conninfo, schema=schema),
        password=hosted.async_password,
    )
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
        identity="headers" if verifier is None else "workspace",
        lifespan=lifespan,
    )


def main() -> None:
    try:
        host = os.environ["DATABRICKS_HOST"].removeprefix("https://").rstrip("/")
        mode = os.environ["BATTEN_IDENTITY_VERIFICATION"]
        if mode not in {"headers", "token"}:
            raise ValueError("BATTEN_IDENTITY_VERIFICATION must be headers or token")
        approvers = load_approvers(
            Path(os.environ["BATTEN_APPROVERS_FILE"]),
            os.environ["BATTEN_APPROVERS_SHA256"],
        )
        app = create_approval_app(
            approvers,
            database_of(approvers),
            os.environ["BATTEN_APP_ORIGIN"],
            Path(os.environ["BATTEN_AUDIT_DIRECTORY"]),
            LedgerKeys(ledger_key(os.environ["BATTEN_LEDGER_KEY"])),
            schema=os.environ["BATTEN_STORE_SCHEMA"],
            verifier=WorkspaceMe(host) if mode == "token" else None,
        )
        port = int(os.environ["DATABRICKS_APP_PORT"])
    except (KeyError, OSError, ValueError) as error:
        sys.exit(f"approval app refused: {error}")
    serve(app, port)


__all__ = [
    "Approvers",
    "create_approval_app",
    "forwarded_identify",
    "load_approvers",
    "main",
    "verified_approver",
]

if __name__ == "__main__":
    main()
