"""`batten-databricks permissions ...`: the operator's path to the permission ledger.

The operator authenticates with the database credential and the ledger key
(`BATTEN_DATABASE_URL`, `BATTEN_LEDGER_KEY`); `--as SUBJECT` names the person acting, who holds
the `operator` role here, so the ledger's own rules still apply: a person never approves what
they wrote, a credential needs two different people, and a decision names the version it saw.
Output is JSON, one object per line."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from batten.asgi.approval import decision_id
from batten.permissions import Approver, Ledger, Listed, PermissionsError, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import COMPONENT, LedgerKeys, PostgresEventStore
from batten.umf_postgres.local.hosted_worker import require_tls_dsn

from ._stores import ledger_key


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="batten-databricks permissions")
    top.add_argument("--schema", default="batten_store")
    top.add_argument("--ledger", default="default")
    sub = top.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list")
    listing.add_argument("--application")
    listing.add_argument("--status")
    for name in ("approve", "reject"):
        decide = sub.add_parser(name)
        decide.add_argument("request", help="a request id or a unique prefix of one")
        decide.add_argument("--as", dest="person", required=True)
        decide.add_argument("--note", default="")
        decide.add_argument("--expires")
    revoke = sub.add_parser("revoke")
    revoke.add_argument("grant", help="a grant id, or the id of its request")
    revoke.add_argument("--as", dest="person", required=True)
    revoke.add_argument("--reason", required=True)
    check = sub.add_parser("check")
    check.add_argument("--manifest", type=Path, required=True)
    check.add_argument("--application", required=True)
    check.add_argument("--resource", action="append", default=[])
    orphans = sub.add_parser("orphans")
    orphans.add_argument("--live-applications", type=Path, required=True)
    prune = sub.add_parser("prune")
    prune.add_argument("--application", required=True)
    prune.add_argument("--as", dest="person", required=True)
    prune.add_argument("--reason", required=True)
    return top


def row(item: Listed) -> dict[str, object]:
    r = item.request
    return {
        "request": r.id,
        "application": r.application,
        "revision": r.revision,
        "key": r.key,
        "risk": r.risk,
        "required": r.required,
        "status": item.status,
        "version": item.version,
        "grant": item.grant,
        "valid_until": item.valid_until,
        "requested_by": r.requested_by,
    }


def expected_keys(manifest: Path, resources: Sequence[str]) -> set[str]:
    """The keys a manifest (`permissions.json`) expects, `<resource>` expanded per resource."""
    value = json.loads(manifest.read_text())
    templates = [r["key"] for r in value["requests"]]
    if not resources and any("<resource>" in t for t in templates):
        raise ValueError("this manifest has <resource> keys: pass --resource")
    return {
        t.replace("<resource>", name) if "<resource>" in t else t
        for t in templates
        for name in (resources if "<resource>" in t else [""])
    }


def check(items: Sequence[Listed], expected: set[str]) -> list[dict[str, object]]:
    """What differs between the ledger and the manifest, for one application: a key that is
    missing or not approved, and a request the manifest does not list. Never decides."""
    by_key: dict[str, list[str]] = {}
    for item in items:
        by_key.setdefault(item.request.key, []).append(item.status)
    problems: list[dict[str, object]] = []
    for key in sorted(expected | set(by_key)):
        statuses = by_key.get(key, [])
        if key not in expected:
            problems.append({"key": key, "problem": "unexpected", "status": statuses})
        elif "approved" not in statuses:
            problems.append({
                "key": key,
                "problem": "not_approved",
                "status": statuses or ["missing"],
            })
    return problems


def operator(person: str) -> Approver:
    if not person.startswith("user:") or len(person) > 128:
        raise ValueError("--as must name a person, such as user:ana@example.com")
    return Approver(person, frozenset({"operator"}))


async def find(ledger: Ledger, reference: str, *, grants: bool = False) -> Listed:
    """The one request `reference` is a prefix of; with `grants`, its grant id counts too."""
    found = [
        i
        for i in await ledger.listing()
        if i.request.id.startswith(reference)
        or (grants and i.grant is not None and i.grant.startswith(reference))
    ]
    if len(found) != 1 or not reference:
        raise PermissionsError("unknown_request")
    return found[0]


async def apply(ledger: Ledger, args: argparse.Namespace) -> list[dict[str, object]]:
    if args.command == "list":
        items = await ledger.listing(args.application)
        return [row(i) for i in items if args.status in (None, i.status)]
    if args.command in {"approve", "reject"}:
        item, who = await find(ledger, args.request), operator(args.person)
        outcome = "approve" if args.command == "approve" else "deny"
        status = await ledger.decide(
            item.request.id,
            outcome,
            who,
            decision_id=decision_id(
                item.request.id, item.version, who.subject, outcome
            ),
            expected_version=item.version,
            expires_at=args.expires,
            note=args.note,
        )
        return [{"request": item.request.id, "status": status}]
    if args.command == "revoke":
        item = await find(ledger, args.grant, grants=True)
        if item.grant is None:
            raise PermissionsError("unknown_request")
        await ledger.revoke(item.grant, args.reason, operator(args.person))
        return [{"request": item.request.id, "grant": item.grant, "status": "revoked"}]
    if args.command == "check":
        found = check(
            await ledger.listing(args.application),
            expected_keys(args.manifest, args.resource),
        )
        return found or [{"status": "matches"}]
    if args.command == "orphans":
        live = set(json.loads(args.live_applications.read_text()))
        return orphans(await ledger.listing(), live)
    return await prune(ledger, args.application, operator(args.person), args.reason)


def orphans(items: Sequence[Listed], live: set[str]) -> list[dict[str, object]]:
    """Applications with open requests or live grants that are not in the deployed list."""
    found: dict[str, dict[str, int]] = {}
    for item in items:
        if item.request.application in live or item.status not in {
            "pending",
            "approved",
        }:
            continue
        counts = found.setdefault(
            item.request.application, {"pending": 0, "approved": 0}
        )
        counts[item.status] += 1
    return [{"application": name, **counts} for name, counts in sorted(found.items())]


async def prune(
    ledger: Ledger, application: str, who: Approver, reason: str
) -> list[dict[str, object]]:
    """End what an application still holds: revoke each live grant, withdraw each pending
    request. Never automatic, since one ledger serves several applications and hosts."""
    done: list[dict[str, object]] = []
    for item in await ledger.listing(application):
        if item.status == "approved" and item.grant is not None:
            await ledger.revoke(item.grant, f"application removed: {reason}", who)
            done.append({"request": item.request.id, "status": "revoked"})
        elif item.status == "pending":
            await ledger.withdraw(item.request.id, f"operator:{who.subject}")
            done.append({"request": item.request.id, "status": "withdrawn"})
    return done


async def run(args: argparse.Namespace, dsn: str, keys: LedgerKeys) -> int:
    source = ConnectionSource(SourceSettings(conninfo=dsn, schema=args.schema))
    try:
        await source.prepare([COMPONENT])
        ledger = Ledger(PostgresEventStore(source, args.ledger, keys=keys), Policy())
        lines = await apply(ledger, args)
        for line in lines:
            print(json.dumps(line, sort_keys=True))
        return 1 if args.command == "check" and lines != [{"status": "matches"}] else 0
    finally:
        await source.aclose()


def permissions_command(argv: list[str]) -> int:
    try:
        args = parser().parse_args(argv)
        dsn = require_tls_dsn(os.environ["BATTEN_DATABASE_URL"])
        keys = LedgerKeys(ledger_key(os.environ["BATTEN_LEDGER_KEY"]))
        return asyncio.run(run(args, dsn, keys))
    except (KeyError, OSError, ValueError, PermissionsError) as error:
        print(f"permissions refused: {error}", file=sys.stderr)
        return 2
