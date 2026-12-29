"""A fabricated application for people admitted by invitation on the local host (SD-034 5.10).

Rowan, a member, may invite somebody from outside to decide one request. Dana and Eli are
fixture outside people. `joined` runs as the worker and lets the new person decide the request
they were invited to, by an entitlement row under their permanent id. Every operation is a
hook; the tables are the approval model's, for its entitlements record."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
from batten.asgi import AppListing
from batten.capabilities import Context, Proceed
from batten.contracts import (
    ArtifactRef,
    InstalledPerson,
    Operation,
    OperationCall,
    OperationOutcome,
    Resource,
)
from batten.hosting.local import LocalApplication, LocalInvitations
from batten.invitations import InvitationError, Scope
from batten.tables import TablePort

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
ALLOWED = LocalInvitations(
    {"enabled": True, "maxLifetimeDays": 7, "maxUses": 5},
    {"decide": ["guest"], "locate": ["guest"]},
)
OPERATIONS = (
    Operation("invite", True),
    Operation("joined", True),
    Operation("decide", True, resource=Resource("request", "id", "decide")),
    Operation("locate", False),
)
PEOPLE: dict[str, dict[str, object]] = {
    "rowan": {
        "profile": {"name": "Rowan"},
        "roles": ["member"],
        "operations": ["invite", "decide", "locate"],
    },
    "worker": {"profile": {"name": "Worker"}, "operations": ["joined"]},
    "dana": {
        "profile": {"name": "Dana"},
        "outside": True,
        "email": "dana@example.org",
        "operations": [],
    },
    "eli": {
        "profile": {"name": "Eli"},
        "outside": True,
        "email": "eli@example.org",
        "operations": [],
    },
}
SETTINGS = {
    "invitations": {
        "invitable": {
            "guest": {
                "inviters": ["member"],
                "scopes": ["request"],
                "sharedLink": True,
            }
        },
        "joined": "joined",
    }
}
INDEX = "<!doctype html><title>Shared requests</title><h1>Shared requests</h1>"


class Refusing:
    """Every operation is a hook, so nothing reaches the execution."""

    def __init__(
        self, tables: TablePort, subjects: Mapping[str, InstalledPerson]
    ) -> None:
        del tables, subjects

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        return OperationOutcome("failed", call.key or "", {}, "not_found")

    async def aclose(self) -> None:
        return None


@dataclass
class SharedRequests:
    """The hooks, and what `joined` was given. `server` gives the local cluster's address
    once the host is open; `joined` writes its row there as the application's batch role,
    or fails without writing it while `refusing`."""

    server: Callable[[], str] = lambda: ""
    joined: list[dict[str, Any]] = field(default_factory=list)
    refusing: bool = False

    async def invite(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        scope = Scope("request", str(call.inputs["request"]))
        email = call.inputs.get("email")
        try:
            issued = await context.invitations().create(
                "guest",
                scope,
                lifetime=timedelta(days=1),
                email=None if email is None else str(email),
                uses=int(str(call.inputs.get("uses", 1))),
            )
        except InvitationError as error:
            return OperationOutcome("failed", call.key or "", {}, error.code)
        return OperationOutcome("succeeded", call.key or "", {"token": issued.token})

    async def on_joined(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        given = dict(call.inputs)
        self.joined.append(given)
        if self.refusing:
            return OperationOutcome("failed", call.key or "", {}, "joined_refused")
        grant(self.server(), str(given["person"]), "decide", str(given["scope_id"]))
        return OperationOutcome("succeeded", call.key or "", {})

    async def decide(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        return OperationOutcome("succeeded", call.key or "", {"id": call.inputs["id"]})

    async def locate(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        return OperationOutcome("succeeded", call.key or "", {"id": call.inputs["id"]})


def assets(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "index.html").write_text(INDEX)
    (directory / "thumbnail.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'/>"
    )
    return directory


def application(
    hooks: SharedRequests, directory: Path, *, allowed: bool = True
) -> LocalApplication:
    """Shared requests, with invitations allowed or, as by default on a local host, not."""
    digest = hashlib.sha256(MODEL.read_bytes())
    digest.update(Path(__file__).read_bytes())
    return LocalApplication(
        AppListing(
            "shared-requests",
            "Shared requests",
            "Ask somebody from outside to decide a request.",
            "thumbnail.svg",
        ),
        ArtifactRef("SR-001", digest.hexdigest()),
        MODEL,
        directory,
        OPERATIONS,
        PEOPLE,
        {subject: "shared_" + subject for subject in PEOPLE},
        {"reviewers": []},
        {
            "module": "approval",
            "schema": "approval_app",
            "ownerRole": "approval_owner",
            "personRole": "approval_person",
            "batchRole": "approval_batch",
            "groupRoles": {"reviewers": "approval_reviewers"},
        },
        Refusing,
        capability_settings=SETTINGS,
        hooks={
            "invite": hooks.invite,
            "joined": hooks.on_joined,
            "decide": hooks.decide,
            "locate": hooks.locate,
        },
        job_subject="worker",
        entitlements={
            "kinds": [{"id": "request", "resolve": "locate"}],
            "actions": ["decide", "invite"],
        },
        roles=frozenset({"member", "guest"}),
        invitations=ALLOWED if allowed else None,
    )


def grant(server: str, subject: str, action: str, request: str) -> None:
    """An allow row for a person, written as the application's batch role."""
    with psycopg.connect(server) as db:
        db.execute("SET ROLE approval_batch")
        db.execute(
            "INSERT INTO approval_app.entitlements (id, subject_kind, subject, action,"
            " resource_kind, resource_id, effect, expires_at) VALUES"
            " (gen_random_uuid()::text, 'person', %s, %s, 'request', %s, 'allow', NULL)",
            (subject, action, request),
        )
