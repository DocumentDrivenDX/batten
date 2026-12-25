from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from batten.asgi.approval import decision_id
from batten.permissions import Approver, Ledger, Listed, PermissionsError, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import COMPONENT, LedgerKeys, PostgresEventStore
from batten.umf_postgres.local.hosted_worker import require_tls_dsn

from ._deployment import Deployment
from ._stores import ledger_key

Release = tuple[str, str]


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="batten-databricks permissions")
    top.add_argument("--schema", default="batten_store")
    top.add_argument("--ledger", default="default")
    sub = top.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list")
    listing.add_argument("--application")
    listing.add_argument("--status")
    listing.add_argument(
        "--unenforced",
        action="store_true",
        help="only approved grants with a narrowed field that no check enforces",
    )
    for name in ("approve", "reject"):
        decide = sub.add_parser(name)
        decide.add_argument("request", help="a request id or a unique prefix of one")
        decide.add_argument("--as", dest="person", required=True)
        decide.add_argument("--note", default="")
        decide.add_argument("--expires")
    release = sub.add_parser(
        "approve-release",
        help="approve the pending requests of one release whose keys are expected",
    )
    release.add_argument("bundle", type=Path)
    release.add_argument("deployment", type=Path)
    release.add_argument("--as", dest="person", required=True)
    release.add_argument(
        "--expect",
        type=Path,
        required=True,
        help="the request keys to approve, in the form `check --manifest` reads",
    )
    release.add_argument("--resource", action="append", default=[])
    release.add_argument("--note", default="")
    release.add_argument("--dry-run", action="store_true")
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
        "unenforced": list(item.unenforced),
        "requested_by": r.requested_by,
    }


def expected_keys(manifest: Path, resources: Sequence[str]) -> set[str]:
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
    found = [
        i
        for i in await ledger.listing()
        if i.request.id.startswith(reference)
        or (grants and i.grant is not None and i.grant.startswith(reference))
    ]
    if len(found) != 1 or not reference:
        raise PermissionsError("unknown_request")
    return found[0]


async def approve(
    ledger: Ledger,
    item: Listed,
    who: Approver,
    outcome: str = "approve",
    *,
    expires: str | None = None,
    note: str = "",
) -> str:
    return await ledger.decide(
        item.request.id,
        outcome,
        who,
        decision_id=decision_id(item.request.id, item.version, who.subject, outcome),
        expected_version=item.version,
        expires_at=expires,
        note=note,
    )


def line(item: Listed, status: str, reason: str = "") -> dict[str, object]:
    r = item.request
    found: dict[str, object] = {
        "request": r.id,
        "application": r.application,
        "revision": r.revision,
        "key": r.key,
        "risk": r.risk,
        "status": status,
    }
    return found | ({"reason": reason} if reason else {})


async def settled(
    ledger: Ledger, item: Listed, who: Approver, note: str
) -> tuple[str, str]:
    try:
        status = await approve(ledger, item, who, note=note)
    except PermissionsError as error:
        if error.code != "approval_conflict":
            return "failed", error.code
        now = [i for i in await ledger.listing() if i.request.id == item.request.id]
        if now and now[0].status == "pending" and now[0].version == item.version:
            return "left", "needs_second_approver"
        return "failed", error.code
    if status == "pending":
        return "left", "needs_second_approver"
    return status, ""


async def approve_release(
    ledger: Ledger,
    release: Release,
    expected: set[str],
    who: Approver,
    *,
    note: str = "",
    dry_run: bool = False,
) -> list[dict[str, object]]:
    items = await ledger.listing()
    ours = [i for i in items if (i.request.application, i.request.revision) == release]
    done: list[dict[str, object]] = []
    stopped = False
    for item in items:
        if item.status != "pending":
            continue
        if (item.request.application, item.request.revision) != release:
            done.append(line(item, "left", "other_release"))
        elif item.request.key not in expected:
            done.append(line(item, "left", "not_expected"))
        elif stopped:
            done.append(line(item, "left", "not_attempted"))
        elif dry_run:
            done.append(line(item, "would_approve"))
        else:
            status, reason = await settled(ledger, item, who, note)
            done.append(line(item, status, reason))
            stopped = status == "failed"
    keys = {i.request.key for i in ours}
    done += [{"key": k, "status": "not_requested"} for k in sorted(expected - keys)]
    mine = [d for d in done if d.get("reason") != "other_release" and "request" in d]
    counts = {
        s: sum(d["status"] == s for d in mine)
        for s in ("approved", "would_approve", "left", "failed")
    }
    application, revision = release
    done.append({
        "summary": True,
        "application": application,
        "revision": revision,
        "found": len(ours),
        "dry_run": dry_run,
        **counts,
        "complete": bool(ours) and counts["left"] == counts["failed"] == 0,
    })
    return done


async def apply(
    ledger: Ledger, args: argparse.Namespace, release: Release | None = None
) -> list[dict[str, object]]:
    if args.command != "approve-release":
        return await operate(ledger, args)
    if release is None:
        raise ValueError("approve-release needs the admitted deployment")
    return await approve_release(
        ledger,
        release,
        expected_keys(args.expect, args.resource),
        operator(args.person),
        note=args.note,
        dry_run=args.dry_run,
    )


async def operate(ledger: Ledger, args: argparse.Namespace) -> list[dict[str, object]]:
    if args.command == "list":
        items = await ledger.listing(args.application)
        if args.unenforced:
            items = [i for i in items if i.status == "approved" and i.unenforced]
        return [row(i) for i in items if args.status in (None, i.status)]
    if args.command in {"approve", "reject"}:
        item, who = await find(ledger, args.request), operator(args.person)
        outcome = "approve" if args.command == "approve" else "deny"
        status = await approve(
            ledger, item, who, outcome, expires=args.expires, note=args.note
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
    done: list[dict[str, object]] = []
    for item in await ledger.listing(application):
        if item.status == "approved" and item.grant is not None:
            await ledger.revoke(item.grant, f"application removed: {reason}", who)
            done.append({"request": item.request.id, "status": "revoked"})
        elif item.status == "pending":
            await ledger.withdraw(item.request.id, f"operator:{who.subject}")
            done.append({"request": item.request.id, "status": "withdrawn"})
    return done


def exit_code(command: str, lines: Sequence[dict[str, object]]) -> int:
    if command == "check":
        return 0 if lines == [{"status": "matches"}] else 1
    if command == "approve-release":
        return 0 if lines[-1]["complete"] else 1
    return 0


async def run(
    args: argparse.Namespace,
    dsn: str,
    keys: LedgerKeys,
    release: Release | None = None,
) -> int:
    source = ConnectionSource(SourceSettings(conninfo=dsn, schema=args.schema))
    try:
        await source.prepare([COMPONENT])
        ledger = Ledger(PostgresEventStore(source, args.ledger, keys=keys), Policy())
        lines = await apply(ledger, args, release)
        for found in lines:
            print(json.dumps(found, sort_keys=True))
        return exit_code(args.command, lines)
    finally:
        await source.aclose()


def permissions_command(
    argv: list[str], admit: Callable[[Path, Path], Deployment]
) -> int:
    try:
        args = parser().parse_args(argv)
        release = None
        if args.command == "approve-release":
            artifact = admit(args.bundle, args.deployment).artifact
            release = (artifact.id, artifact.digest)
        dsn = require_tls_dsn(os.environ["BATTEN_DATABASE_URL"])
        keys = LedgerKeys(ledger_key(os.environ["BATTEN_LEDGER_KEY"]))
        return asyncio.run(run(args, dsn, keys, release))
    except (KeyError, OSError, ValueError, PermissionsError) as error:
        print(f"permissions refused: {error}", file=sys.stderr)
        return 2
