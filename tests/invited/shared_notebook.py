"""A fabricated notebook for the local host on a shared table installation (SD-035 3.8).

The notes table is the shared-person notebook's: every person reads and writes the notes whose
owner is their signed permanent id. The entitlements record is the approval desk's, which
invitations need. Rowan, a member, may invite somebody from outside to the notebook; Dana and
Eli are fixture outside people, and a guest may add and list their own notes."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
from batten.asgi import AppListing
from batten.capabilities import Context, Proceed
from batten.contracts import (
    Actor,
    ArtifactRef,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local import LocalApplication, LocalInvitations
from batten.invitations import InvitationError, Scope
from batten.tables import TablePort
from batten.tables.execution import TableExecution
from psycopg import sql
from shared_person_model import CONFIGURATION, MODULE, SCHEMA, model

APPROVAL = Path(__file__).resolve().parents[2] / "examples/approval-desk/model"
NOTES = ["add_note", "list_notes"]
TABLE_CALLS = [*NOTES, *("tables." + name for name in NOTES)]
OPERATIONS = (
    Operation("add_note", True),
    Operation("list_notes", False),
    Operation("invite", True),
    Operation("joined", True),
    Operation("locate", False),
    Operation("whoami", False),
)
ALLOWED = LocalInvitations(
    {"enabled": True, "maxLifetimeDays": 7, "maxUses": 5},
    {name: ["guest"] for name in [*TABLE_CALLS, "whoami"]},
)
PEOPLE: dict[str, dict[str, object]] = {
    "rowan": {
        "profile": {"name": "Rowan"},
        "roles": ["member"],
        "operations": [*TABLE_CALLS, "invite", "locate", "whoami"],
    },
    "sasha": {
        "profile": {"name": "Sasha"},
        "roles": ["member"],
        "operations": [*TABLE_CALLS, "whoami"],
    },
    "worker": {"profile": {"name": "Worker"}, "operations": ["joined"]},
    **{
        name: {
            "profile": {"name": name.title()},
            "outside": True,
            "email": f"{name}@example.org",
            "operations": [],
        }
        for name in ("dana", "eli")
    },
}
SETTINGS = {
    "invitations": {
        "invitable": {
            "guest": {
                "inviters": ["member"],
                "scopes": ["notebook"],
                "sharedLink": True,
            }
        },
        "joined": "joined",
    }
}
DATABASE = {k: v for k, v in CONFIGURATION.items() if not k.startswith("identity")}


def notebook() -> dict[str, Any]:
    """The notebook with the approval desk's entitlements record, for the notebook kind."""
    found = model()
    approval = json.loads((APPROVAL / "approval.umf.json").read_text())
    desk = approval["modules"][0]
    table = next(
        t
        for t in desk["extensions"]["umf.tables"]["tables"]
        if t["name"] == "entitlements"
    )
    named = {table["record"]["element"]} | {
        ref["element"] for ref in (c["field"] for c in table["columns"])
    }
    elements = [copy.deepcopy(e) for e in desk["elements"] if e["id"] in named]
    text = json.dumps({"elements": elements, "table": table})
    moved = json.loads(text.replace('"module": "approval"', f'"module": "{MODULE}"'))
    for check in moved["table"]["checks"]:
        values = check["expression"]["values"]
        if check["name"] == "entitlement_action":
            values[:] = [{"string": "invite"}, {"string": "*"}]
        if check["name"] == "entitlement_resource_kind":
            values[:] = [{"string": "notebook"}]
    module = found["modules"][0]
    module["elements"].extend(moved["elements"])
    module["extensions"]["umf.tables"]["tables"].append(moved["table"])
    return found


class Hooks:
    """`invite` and the operations a hook answers; `joined` is told whom it admitted.
    `whoami` answers the caller's permanent id, which `permanent` gives once the host is open,
    so that a client can name itself as a note's owner."""

    def __init__(self) -> None:
        self.joined: list[dict[str, Any]] = []
        self.permanent: Callable[[Actor], str] = lambda _actor: ""

    async def invite(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        issued = await self._issued(call, context)
        if isinstance(issued, InvitationError):
            return OperationOutcome("failed", call.key or "", {}, issued.code)
        return OperationOutcome("succeeded", call.key or "", {"token": issued})

    async def _issued(self, call: OperationCall, context: Context) -> Any:
        try:
            made = await context.invitations().create(
                "guest",
                Scope("notebook", str(call.inputs["notebook"])),
                lifetime=timedelta(days=1),
                email=str(call.inputs["email"]),
            )
        except InvitationError as error:
            return error
        return made.token

    async def on_joined(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        self.joined.append(dict(call.inputs))
        return OperationOutcome("succeeded", call.key or "", {})

    async def whoami(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        return OperationOutcome("succeeded", "", {"id": self.permanent(call.actor)})

    async def locate(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        return OperationOutcome("succeeded", call.key or "", {"id": call.inputs["id"]})


def execution(tables: TablePort, subjects: Mapping[str, str]) -> TableExecution:
    return TableExecution(tables, OPERATIONS)


def application(hooks: Hooks, root: Path) -> LocalApplication:
    source = root / "notebook.umf.json"
    if not source.exists():
        source.write_text(json.dumps(notebook()))
        (root / "web").mkdir()
        (root / "web/index.html").write_text(
            "<!doctype html><title>Notebook</title><h1>Notebook</h1>"
        )
        (root / "web/thumbnail.svg").write_text(
            "<svg xmlns='http://www.w3.org/2000/svg'/>"
        )
    digest = hashlib.sha256(source.read_bytes())
    digest.update(Path(__file__).read_bytes())
    return LocalApplication(
        AppListing("notebook", "Notebook", "Fabricated notes", "thumbnail.svg"),
        ArtifactRef("NB-002", digest.hexdigest()),
        source,
        root / "web",
        OPERATIONS,
        PEOPLE,
        {},
        {},
        dict(DATABASE),
        execution,
        capability_settings=SETTINGS,
        hooks={
            "invite": hooks.invite,
            "joined": hooks.on_joined,
            "locate": hooks.locate,
            "whoami": hooks.whoami,
        },
        job_subject="worker",
        entitlements={
            "kinds": [{"id": "notebook", "resolve": "locate"}],
            "actions": ["invite"],
        },
        roles=frozenset({"member", "guest"}),
        invitations=ALLOWED,
    )


def grant(server: str, subject: str, notebook: str) -> None:
    """An allow row for `subject` to invite to `notebook`, written as the cluster's owner."""
    with psycopg.connect(server) as db:
        db.execute(
            sql.SQL(
                "INSERT INTO {}.entitlements (id, subject_kind, subject, action,"
                " resource_kind, resource_id, effect, expires_at) VALUES"
                " (gen_random_uuid()::text, 'person', %s, 'invite', 'notebook', %s,"
                " 'allow', NULL)"
            ).format(sql.Identifier(SCHEMA)),
            (subject, notebook),
        )


def permanent_of(local: Any) -> Callable[[Actor], str]:
    """The permanent id the open local host signs `actor`'s calls for."""

    def found(actor: Actor) -> str:
        held = local.identities.permanent(actor)
        return "" if held is None else str(held[0])

    return found
