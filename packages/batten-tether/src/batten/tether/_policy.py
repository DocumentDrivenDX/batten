"""Tether's one policy decision point, composed by batten (CONTRACT-033, ADR-022).

The first refusal wins: the request carries no host actor; the host no longer admits the person;
the ledger refuses; the person no longer holds a resource the session is about, when the host declares entitlements (CONTRACT-035);
the application's `authorize` hook refuses or raises. Tether's allow-all default is never
installed.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from batten.contracts import Actor as HostActor
from batten.contracts import AuditFacts

from tether.client import AuthzRequest, Decision, ExecutionDenied

from ._entitlements import SessionEntitlements
from ._follow import FOLLOWED, Record, stream_for
from ._identity import HostCredential, host_credential
from ._reads import Asked
from ._session import HeldScopes, reuse_for, session_of

Guard = Callable[[str], Awaitable[bool]]
Admitted = Callable[[HostActor], Awaitable[bool]]
NOT_ADMITTED = "person_not_admitted"
"""The reason in the audit record. Tether and the person are told `policy_denied`."""
# Writes a refused gate's frame: actor, resource, session, status, the refused resource.
RefusalFrame = Callable[[HostActor, str, str | None, str, AuditFacts], Awaitable[None]]


@dataclass(frozen=True)
class AgentRequest(Asked):
    """What the application's hook sees: the host actor, Tether's action and resource, the
    session and its held scope, and for a tool dispatch (`action == "dispatch"`) the agent,
    the operation and the validated arguments, so a record-level rule can read the record as
    the actor and compare it with the scope on every call (SD-010 section 4).

    `session_id` is None only where no session exists yet or the person's own list is read
    (the resource is `owner:<subject>`). `held` is what `AgentRuntime.start_session` set, and
    is empty for a session a client created.

    `query` reads a record as `actor`, at every gate. A query that does not succeed makes
    the decision a denial."""

    actor: HostActor
    action: str
    resource: str
    held: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: dict[str, tuple[str, ...]]()
    )
    agent: str | None = None
    operation: str | None = None
    arguments: Mapping[str, object] | None = None
    session_id: str | None = None


Authorize = Callable[[AgentRequest], Awaitable[bool]]


class SessionActors:
    """The host credential last seen for each session and subject on an allowed policy request.

    Tether's provider hooks receive the session but not the actor; Tether asks the policy
    `read_session` for the session (with the turn's actor) when a turn starts and when it
    reads the session's messages before each model step, so the state facts and the role
    check act as the turn's actor. Tether asks the policy before its own owner check, so the
    map is keyed by subject too, and a hook reads only the session owner's entry: another
    person asking about the session id cannot stand in for the owner. Bounded and in memory."""

    def __init__(self, capacity: int = 4096) -> None:
        self._seen: OrderedDict[tuple[str, str], HostCredential] = OrderedDict()
        self._capacity = capacity

    def remember(self, session_id: str, credential: HostCredential) -> None:
        key = (session_id, credential.actor.subject)
        self._seen.pop(key, None)
        self._seen[key] = credential
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)

    def get(self, session_id: str, owner: str) -> HostCredential | None:
        return self._seen.get((session_id, owner))


class BattenPolicy:
    """`tether.client.Policy` for a batten host. `AgentRuntime` composes it; without `scopes`
    there is no held scope to read outside a turn, so a gate that needs one refuses."""

    def __init__(
        self,
        actors: SessionActors,
        guard: Guard,
        admitted: Admitted,
        authorize: Authorize | None = None,
        scopes: HeldScopes | None = None,
        entitlements: SessionEntitlements | None = None,
        refusal: RefusalFrame | None = None,
        followed: Record | None = None,
    ) -> None:
        self._actors, self._guard, self._authorize = actors, guard, authorize
        self._admitted = admitted
        self._scopes = scopes or HeldScopes()
        self._entitlements, self._refusal = entitlements, refusal
        self._followed = followed

    async def authorize(self, request: AuthzRequest) -> Decision:
        credential = host_credential(request.actor)
        if credential is None:
            return Decision(allowed=False, reason="denied")
        try:
            refused = await self._standing(request, credential.actor)
            if refused is None:
                refused = await self._resources(request, credential.actor)
        except Exception:
            refused = "policy_unavailable"
        if refused is not None:
            return Decision(allowed=False, reason=refused)
        if request.action == "read_session" and not request.resource.startswith(
            "owner:"
        ):
            self._actors.remember(request.resource, credential)
        return await self._allowed(request, credential.actor)

    async def _allowed(self, request: AuthzRequest, actor: HostActor) -> Decision:
        """A follower's stream writes its own rows: one as it opens, then one for each event."""
        stream = stream_for(request)
        if stream is None or not stream.following or self._followed is None:
            return Decision(allowed=True, reason="allowed")
        if not stream.opened:
            session = session_of(request)
            try:
                await stream.open(actor, request.resource, session, self._followed)
            except ExecutionDenied:
                return Decision(allowed=False, reason="policy_unavailable")
        return Decision(allowed=True, reason=FOLLOWED)

    async def _standing(self, request: AuthzRequest, actor: HostActor) -> str | None:
        """Whether the host still admits the person, asked at every gate, then the ledger. A
        turn and a follower go on long after the request that the host's gate let in."""
        if not await self._admitted(actor):
            if self._refusal is not None:
                await self._refusal(
                    actor,
                    request.resource,
                    session_of(request),
                    f"{NOT_ADMITTED} gate={request.action}",
                    AuditFacts(),
                )
            return "policy_denied"
        return None if await self._ledger(request) else "policy_denied"

    async def _resources(self, request: AuthzRequest, actor: HostActor) -> str | None:
        """The entitlement check on the held scope, then the application's hook."""
        if self._entitlements is None and self._authorize is None:
            return None
        session_id, held = session_of(request), dict(request.held)
        if not held and session_id is not None:
            # Tether sends the scope only while a turn runs.
            held = await self._scopes.of(session_id, request.actor)
        if self._entitlements is not None:
            refused = await self._entitlements.held(
                actor, held, session_id or "", reuse_for(request)
            )
            if refused is not None:
                if self._refusal is not None:
                    status = f"{refused.reason} gate={request.action}"
                    await self._refusal(
                        actor, request.resource, session_id, status, refused.facts
                    )
                return "policy_unavailable" if refused.unavailable else "policy_denied"
        if self._authorize is None:
            return None
        allowed = await self._authorize(
            AgentRequest(
                actor,
                request.action,
                request.resource,
                held,
                session_id=session_id,
            )
        )
        return None if allowed is True else "policy_denied"

    async def _ledger(self, request: AuthzRequest) -> bool:
        """`call_model` needs `model/alias/<alias>`. The agent and tool grants are checked by
        the batten provider, which knows the agent; Tether's request does not name it."""
        if request.action != "call_model":
            return True
        alias = request.resource.removeprefix("model:")
        return await self._guard(f"model:stream:{alias}")
