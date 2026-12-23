"""People admitted by invitation on the local host (SD-034 5.10).

The local host's people are development identities fixed at `init`. Fixture outside people are
entries marked `"outside": true`: they are not workspace users, they sign in like anybody, and
the shared door (`batten.hosting.invited`) admits them by a link over loopback, through the same
code and tables as a Databricks App. The invitation store is the identity component in a stores
schema of the local cluster, created at `init` as the agent store is."""

from __future__ import annotations

import logging
import time
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from batten.asgi import IngressDenials, LocalIdentities
from batten.capabilities import Caller, InvitationsBindingConfig
from batten.contracts import Actor, Observations, Operation
from batten.entitlements import parse_entitlements
from batten.hosting.invited import (
    JOIN_PATH,
    SCRIPT_PATH,
    STATIC,
    FirstAdmissions,
    InvitationsPlan,
    InvitedDoor,
    LateHost,
    invitations_config,
    page,
    read_body,
    script,
)
from batten.invitations import (
    Admission,
    Invitation,
    Join,
    Joined,
    Person,
    Scope,
    Store,
    check_release,
    parse_allowance,
    parse_declaration,
)
from batten.postgres import (
    ConnectionSource,
    SourceSettings,
    StoreUnavailable,
    migrate,
)
from batten.postgres.identity import COMPONENT
from batten.postgres.invitations import PostgresInvitations
from batten.runtime import Host
from batten.umf_postgres.local import LocalTables
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from ._bundle import TABLES

if TYPE_CHECKING:
    from ._application import LocalApplication, LocalInvitations

LOGIN = "batten_invitations_runtime"
SCHEMA = "batten_store"
WINDOW_SECONDS = 60.0
"""How long an outside person's admissions are trusted before they are read again."""
_LOG = logging.getLogger("batten.hosting.local")


class LocalPeople(LocalIdentities):
    """The local people and the fixture outside people. An outside person has an `email` and
    no roles or operations of their own. Every call they make is refused until the door
    admits them; then their roles are those of their live admissions, their operations those
    the grants give those roles, and their entitlements are decided under their permanent id.
    They belong to no group in `memberships`.

    On a shared table installation (SD-035 3.8) each person has a permanent id: a development
    identity the `local:` id in `ids`, an outside person their admission's key. A person's
    first admission is then recorded by `first_admissions` before their first call goes on;
    the job subject's batch actor is not a person admitted, and records none."""

    def __init__(
        self,
        people: Mapping[str, Mapping[str, object]],
        *,
        max_sessions: int,
        ttl_seconds: float,
        roles: Collection[str] = (),
        memberships: Mapping[str, Collection[str]] | None = None,
    ) -> None:
        marked = {s: e.get("outside", False) for s, e in people.items()}
        if any(type(value) is not bool for value in marked.values()):
            raise ValueError("outside is true or false")
        self.outside = frozenset(s for s, value in marked.items() if value)
        for subject in self.outside:
            entry = people[subject]
            if (
                not isinstance(entry.get("email"), str)
                or "roles" in entry
                or entry.get("operations") != []
            ):
                raise ValueError(
                    "an outside person has an email, no roles and no operations"
                )
        held = {s for members in (memberships or {}).values() for s in members}
        if not held.isdisjoint(self.outside):
            raise ValueError("an outside person belongs to no group")
        super().__init__(
            people, max_sessions=max_sessions, ttl_seconds=ttl_seconds, roles=roles
        )
        self.door: InvitedDoor | None = None
        self.grants: Mapping[str, frozenset[str]] = {}
        self.ids: Mapping[str, str] = {}
        self.first_admissions: FirstAdmissions | None = None

    def who(self, actor: Actor) -> Person:
        """A local person's subject is their stable id; the address is their entry's."""
        entry = super().entry(actor.subject) or {}
        return Person(actor.subject, actor.subject, str(entry.get("email", "")))

    def _held(self, subject: str) -> Mapping[str, Any] | None:
        door = self.door
        return None if door is None else door.held.entry(subject)

    def entry(self, subject: str) -> Mapping[str, object] | None:
        if subject not in self.outside:
            return super().entry(subject)
        return None if super().entry(subject) is None else self._held(subject)

    def can(self, subject: str, operation: str) -> bool:
        return subject not in self.outside and super().can(subject, operation)

    async def still_admitted(self, actor: Actor) -> bool:
        if not await super().still_admitted(actor):
            return False
        if actor.subject not in self.outside:
            return True
        door = self.door
        return (
            actor.kind == "person"
            and door is not None
            and await door.admit(actor) is None
        )

    async def check(self, actor: Actor, operation: str) -> bool:
        if not await self._allowed(actor, operation):
            return False
        first = self.first_admissions
        if first is None or actor.kind != "person":
            return True
        found = self.permanent(actor)
        return found is not None and await first.admit(actor, *found) is None

    async def _allowed(self, actor: Actor, operation: str) -> bool:
        if actor.subject not in self.outside:
            return await super().check(actor, operation)
        if not await self.still_admitted(actor):
            return False
        held = self._held(actor.subject)
        roles = () if held is None else held["roles"]
        return not self.grants.get(operation, frozenset()).isdisjoint(roles)

    def permanent(self, actor: Actor) -> tuple[str, str] | None:
        """On a shared installation, the person's permanent id and the door that admitted
        them: `development` or `invitation`."""
        if actor.subject not in self.outside:
            found = self.ids.get(actor.subject)
            return None if found is None else (found, "development")
        held = self._held(actor.subject)
        return None if held is None else (str(held["key"]), "invitation")

    def person(self, actor: Actor) -> str:
        """The subject a person's entitlement rows name (SD-034 5.4)."""
        if actor.subject not in self.outside:
            return actor.subject
        held = self._held(actor.subject)
        if held is None:
            raise RuntimeError("the person's admission is not known")
        return str(held["key"])

    async def caller(self, actor: Actor) -> Caller | None:
        """Who a person actor is for `context.invitations()`, with the roles they hold."""
        if actor.kind != "person" or not await self.still_admitted(actor):
            return None
        entry = self.entry(actor.subject)
        if entry is None:
            return None
        roles = cast(list[str], entry.get("roles", []))
        return Caller(self.who(actor), frozenset(roles))


def local_plan(
    settings: Mapping[str, object],
    given: LocalInvitations | None,
    *,
    roles: Collection[str],
    operations: Mapping[str, Operation],
    entitlements: Mapping[str, object] | None,
    job_operations: Collection[str] | None,
) -> InvitationsPlan | None:
    """The application's declaration and the local allowance; None when it declares none.
    Refuses a declaration the application does not match, grants that name what it does not
    declare, and an allowance without a job subject that may call `joined`. A grant may name
    `tables.<operation>`, the table command of a declared operation, as a release does."""
    if "invitations" not in settings:
        if given is not None:
            raise ValueError("LocalApplication.invitations needs declared invitations")
        return None
    declaration = parse_declaration(settings["invitations"])
    if entitlements is None:
        raise ValueError("invitations need the application to declare entitlements")
    entitled = parse_entitlements(entitlements)
    check_release(
        declaration,
        roles=roles,
        operations=operations,
        kinds=entitled.kinds,
        actions=entitled.actions,
    )
    allowance = None if given is None else parse_allowance(given.allowance)
    if given is None or allowance is None:
        return InvitationsPlan(declaration, None)
    for operation, named in given.grants.items():
        declared = (
            operation in operations or operation.removeprefix(TABLES) in operations
        )
        if not declared or isinstance(named, str):
            raise ValueError(f"grants name an undeclared operation: {operation}")
        if not set(named) <= set(roles):
            raise ValueError(f"grants of {operation} name undeclared roles")
    if job_operations is None or declaration.joined not in job_operations:
        raise ValueError("the job subject may not call `joined`")
    return InvitationsPlan(declaration, allowance)


class LocalInvitationStore:
    """The invitation store in the stores schema of the local cluster. `provision` creates it
    before the host opens; `open` opens it as a login that owns nothing and never migrates.
    Until then every call is `StoreUnavailable`."""

    def __init__(self, tables: LocalTables, application: str) -> None:
        self._tables, self._application = tables, application
        self._source: ConnectionSource | None = None
        self._store: PostgresInvitations | None = None

    async def provision(self) -> None:
        async with self._tables.administrator(LOGIN) as conninfo:
            await migrate(conninfo, SCHEMA, [LOGIN], [COMPONENT])

    async def open(self) -> None:
        settings = SourceSettings(self._tables.conninfo(LOGIN), SCHEMA, max_size=4)
        source = ConnectionSource(settings, name="batten.invitations")
        try:
            await source.prepare([COMPONENT])
        except BaseException:
            await source.aclose()
            raise
        self._source = source
        self._store = PostgresInvitations(source, self._application)

    async def aclose(self) -> None:
        source, self._source, self._store = self._source, None, None
        if source is not None:
            await source.aclose()

    def _found(self) -> Store:
        if self._store is None:
            raise StoreUnavailable()
        return self._store

    async def add(self, invitation: Invitation) -> None:
        await self._found().add(invitation)

    async def get(self, id: str) -> Invitation | None:
        return await self._found().get(id)

    async def listed(self, scope: Scope) -> tuple[Invitation, ...]:
        return await self._found().listed(scope)

    async def join(self, join: Join) -> Joined:
        return await self._found().join(join)

    async def revoke(self, id: str, at: datetime) -> Invitation:
        return await self._found().revoke(id, at)

    async def admissions(self, user_id: str) -> tuple[Admission, ...]:
        return await self._found().admissions(user_id)

    async def remove(self, person_id: str, scope: Scope, at: datetime) -> int:
        return await self._found().remove(person_id, scope, at)


class LocalInvited:
    """Invitations on the local host: the binding of `context.invitations()`, and where the
    application allows them, the store, the door and its join routes."""

    def __init__(
        self,
        plan: InvitationsPlan | None,
        people: LocalPeople,
        tables: LocalTables,
        log: Observations,
        application: str,
        grants: Mapping[str, Collection[str]],
    ) -> None:
        self.plan, self._people = plan, people
        self.store: LocalInvitationStore | None = None
        if plan is not None and plan.allowance is not None:
            self.store = LocalInvitationStore(tables, application)
            people.door = InvitedDoor(
                self.store,
                log,
                WINDOW_SECONDS,
                time.monotonic,
                lambda: datetime.now(UTC),
                people.who,
                _LOG,
            )
            people.grants = {op: frozenset(named) for op, named in grants.items()}

    def binding(self, gate: LateHost) -> InvitationsBindingConfig | None:
        if self.plan is None:
            return None
        return invitations_config(self.plan, self.store, gate, self._people.caller)

    def joining(self, gate: LateHost, actor: Actor | None, seconds: float) -> None:
        """Once the host exists, the door runs `joined` as the job subject's batch actor."""
        door, plan = self._people.door, self.plan
        if door is None or plan is None:
            return
        if actor is None:
            raise ValueError("the job subject may not call `joined`")
        door.runner = gate.runner(plan.declaration.joined, actor, seconds)

    def routes(self, host: Host) -> tuple[BaseRoute, ...]:
        """The join page and its script, and the join itself under `/api`, where the local
        session cookie is sent. None where the application does not allow invitations."""
        people = self._people
        if people.door is None:
            return ()
        denials = IngressDenials.shared(host)

        async def refuse(reason: str, actor: Actor | None = None) -> Response:
            await denials.refuse(reason, actor)
            return JSONResponse({"code": "denied"}, status_code=403, headers=STATIC)

        def root(request: Request) -> str:
            return str(request.scope.get("root_path", ""))

        async def shown(request: Request) -> Response:
            found = page(root(request) + SCRIPT_PATH)
            return Response(found, media_type="text/html", headers=STATIC)

        async def code(request: Request) -> Response:
            here = root(request)
            found = script(here + "/api" + JOIN_PATH, here + "/")
            return Response(found, media_type="text/javascript", headers=STATIC)

        async def joining(request: Request) -> Response:
            actor = people.resolve(request.cookies.get("batten_local"))
            door = people.door
            if actor is None or actor.kind != "person" or door is None:
                return await refuse("no_session")
            body = await read_body(request)
            given = body if isinstance(body, dict) else {}
            token, fields = given.get("token"), given.get("fields", {})
            reason = await door.check(actor, token, fields)
            if reason is not None:
                return await refuse(reason, actor)
            on_roster = actor.subject not in people.outside
            if await door.join(actor, cast(str, token), cast(dict, fields), on_roster):
                return JSONResponse(
                    {"status": "denied", "code": "denied"},
                    status_code=403,
                    headers=STATIC,
                )
            return JSONResponse({"status": "joined"}, headers=STATIC)

        return (
            Route(JOIN_PATH, shown, methods=["GET"]),
            Route(SCRIPT_PATH, code, methods=["GET"]),
            Route("/api" + JOIN_PATH, joining, methods=["POST"]),
        )


def local_invited(
    application: LocalApplication,
    people: LocalPeople,
    tables: LocalTables,
    log: Observations,
) -> LocalInvited:
    """Invitations as the application allows them, with the job subject's operations."""
    job, given = application.job_subject, application.invitations
    entry = None if job is None else application.people.get(job)
    plan = local_plan(
        application.capability_settings,
        given,
        roles=application.roles,
        operations={operation.id: operation for operation in application.operations},
        entitlements=application.entitlements,
        job_operations=None if entry is None else cast(list[str], entry["operations"]),
    )
    return LocalInvited(
        plan,
        people,
        tables,
        log,
        application.artifact.id,
        {} if given is None else given.grants,
    )
