"""The Databricks provider of `batten.identity/1`.

Two faces, one `check`:

- a signed-in person, resolved from the headers Databricks Apps forwards
  (`x-forwarded-email`, `x-forwarded-user`) against the deployment's roster, and allowed an
  operation only when one of their roles is among the roles the application declares for it;
- the environment's service principal, as a batch actor, for the declared job functions only.
  It never arrives over HTTP;
- an application's own server, as a companion (SD-023): a service actor that arrives only on
  the companion's socket, for the operations its release lists.

The person's forwarded access token is held for the one request that carries it, in a
`TokenVault`, and `ForwardedCredentials` hands it to a declared use for that person's own call and
nobody else's. Nothing here is durable. `Actor.delegation` is not used for the token: the
generated UMF providers refuse an actor that carries one."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Awaitable, Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Protocol, cast
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener
from urllib.request import Request as HttpRequest

from batten.contracts import Actor
from batten.hosting.local.artifacts import may_call
from starlette.requests import Request

from ._credentials import CEILING_SECONDS, ForwardedCredentials, TokenVault
from ._deployment import IDENTITY, Deployment, JobsPlan

INTERFACE = {"id": "batten.identity", "version": "1"}
TOKEN_HEADER = "x-forwarded-access-token"
MAX_HEADER_BYTES = 256
# A forwarded access token is a JWT: 1,264 bytes on the dev workspace (2026-12-09).
MAX_TOKEN_BYTES = 8192
SNAPSHOT = "snapshot"
UNVERIFIED = "unverified"


class JobIdentity:
    """Admits the service principal, as a batch actor, for the plan's functions only. It
    needs the roles a person would: a function whose action names roles the principal does not
    hold, or declares no authorization, is refused before a hook runs."""

    def __init__(self, deployment: Deployment, plan: JobsPlan) -> None:
        self._entry = deployment.identities[plan.run_as]
        self._subject, self._functions = plan.run_as, plan.functions
        roles = cast(list[str], self._entry["roles"])
        self._granted = frozenset(
            f for f in plan.functions if may_call(deployment.grants, f, roles)
        )

    def actor(self) -> Actor:
        return Actor(self._subject, session=self._entry["id"], kind="batch")

    async def check(self, actor: Actor, operation: str) -> bool:
        return (
            actor == self.actor()
            and operation in self._functions
            and operation in self._granted
        )


Verified = tuple[str, str] | tuple[str, str, frozenset[str]]


class TokenVerifier(Protocol):
    """Who a workspace says this token belongs to: `(user id, user name)`, or None. A verifier
    that also reads the person's workspace groups returns `(user id, user name, group ids)`:
    all of the person's groups as the workspace reports them (nested ones, if it reports them),
    or None when they could not be read."""

    def __call__(self, token: str) -> Awaitable[Verified | None]: ...


class _NoRedirect(HTTPRedirectHandler):
    """A redirect would carry the bearer token to another host; refuse it."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_OPENER = build_opener(_NoRedirect)


class WorkspaceMe:
    """Verifies a token by asking the workspace who it belongs to (SCIM `Me`), and reads the
    person's group ids from the same answer. Databricks documents `Me` as listing inherited
    groups too (type `indirect`), so nesting would be the workspace's to resolve; the dev
    workspace showed only `direct` entries, so that is documented, not observed. A `groups`
    value that is not a list of objects with string ids is a failed read, not an empty one.
    This stricter parse and the 64 KiB cap apply to every `token`-mode deployment.

    The caller sends only the token it was given, to the workspace host the deployment names,
    to the workspace host only (no redirects), with a per-read timeout, a total deadline and a
    response cap. Any failure is `None`: unknown, never "let it through"."""

    path = "/api/2.0/preview/scim/v2/Me"

    def __init__(
        self,
        host: str,
        timeout: float = 3.0,
        limit: int = 65536,
        deadline: float = 5.0,
        scheme: str = "https",
        *,
        require_active: bool = False,
    ) -> None:
        self._url = f"{scheme}://{host}{self.path}"
        self._timeout, self._limit, self._deadline = timeout, limit, deadline
        self._require_active = require_active

    def _body(self, token: str) -> bytes | None:
        """The response, read in chunks inside the total deadline, or None."""
        request = HttpRequest(self._url, headers={"Authorization": f"Bearer {token}"})
        stop = time.monotonic() + self._deadline
        body = b""
        try:
            with _OPENER.open(request, timeout=self._timeout) as response:
                while len(body) <= self._limit and time.monotonic() < stop:
                    chunk = response.read1(4096)
                    if not chunk:
                        return body
                    body += chunk
        except (OSError, ValueError, HTTPError):
            return None
        return None

    def _fetch(self, token: str) -> Verified | None:
        body = self._body(token)
        if body is None or len(body) > self._limit:
            return None
        try:
            value = json.loads(body)
        except ValueError:
            return None
        if not isinstance(value, dict) or (
            self._require_active and value.get("active") is not True
        ):
            return None
        identifier, name = value.get("id"), value.get("userName")
        if not isinstance(identifier, str) or not isinstance(name, str):
            return None
        groups = _group_ids(value.get("groups", []))
        return None if groups is None else (identifier, name, groups)

    async def __call__(self, token: str) -> Verified | None:
        return await asyncio.to_thread(self._fetch, token)

    def __repr__(self) -> str:
        return "WorkspaceMe()"


def _group_ids(listed: object) -> frozenset[str] | None:
    """The ids in a SCIM `groups` list, or None when the list is not well formed."""
    if not isinstance(listed, list) or any(
        not isinstance(g, dict) or not isinstance(g.get("value"), str) for g in listed
    ):
        return None
    return frozenset(g["value"] for g in listed)


def _clean(value: str, limit: int = MAX_HEADER_BYTES) -> bool:
    return (
        0 < len(value.encode()) <= limit and value.isprintable() and "\n" not in value
    )


class ForwardedPeople:
    """Resolves the forwarded person against the roster, and says why when it cannot."""

    def __init__(self, people: Mapping[str, Mapping[str, object]]) -> None:
        self.people = people

    def identify(self, request: Request) -> Actor | str:
        """The actor, or the reason class for refusing: `absent`, `ambiguous`, `malformed`,
        `unknown` or `mismatch`. The reason never carries a header value."""
        emails = request.headers.getlist("x-forwarded-email")
        subjects = request.headers.getlist("x-forwarded-user")
        if not emails and not subjects:
            return "absent"
        if len(emails) != 1 or len(subjects) != 1:
            return "ambiguous"
        if not _clean(emails[0]) or not _clean(subjects[0]):
            return "malformed"
        user = f"user:{emails[0]}"
        entry = self.people.get(user)
        if entry is None:
            return "unknown"
        if not hmac.compare_digest(subjects[0].encode(), str(entry["id"]).encode()):
            return "mismatch"
        return Actor(user, session=subjects[0])

    def resolve(self, request: Request) -> Actor | None:
        found = self.identify(request)
        return found if isinstance(found, Actor) else None


class DatabricksPersonIdentities:
    """Bind verified Apps proxy people to a roster and declared operation grants."""

    provider = IDENTITY

    def __init__(
        self,
        people: dict[str, dict[str, object]],
        grants: Mapping[str, frozenset[str] | None],
        verifier: TokenVerifier | None = None,
        *,
        verification_ttl: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        group_roles: Mapping[str, frozenset[str]] | None = None,
        token_ceiling: float = CEILING_SECONDS,
    ) -> None:
        if group_roles and verifier is None:
            raise ValueError("group roles need token verification")
        self.people = people
        self._group_roles = group_roles or {}
        self._groups: dict[str, tuple[frozenset[str], float]] = {}
        self._grants = grants
        self._forwarded = ForwardedPeople(self.people)
        self.vault = TokenVault(token_ceiling, clock)
        self.credentials = ForwardedCredentials(self.vault)
        self._verifier, self._ttl, self._clock = verifier, verification_ttl, clock
        self._verified: dict[str, tuple[str, str, float, frozenset[str] | None]] = {}

    @property
    def verifies_tokens(self) -> bool:
        return self._verifier is not None

    def identify(self, request: Request) -> Actor | str:
        return self._forwarded.identify(request)

    def resolve(self, request: Request) -> Actor | None:
        return self._forwarded.resolve(request)

    async def check(self, actor: Actor, operation: str) -> bool:
        if actor.kind != "person" or not actor.subject.startswith("user:"):
            return False
        entry = self.people.get(actor.subject)
        if (
            entry is None
            or actor.session is None
            or not hmac.compare_digest(
                actor.session.encode(), str(entry["id"]).encode()
            )
        ):
            return False
        return self._granted(self.effective(actor.subject, entry), operation)

    @property
    def effective_people(self) -> Mapping[str, dict[str, Any]]:
        """The roster with each person's effective roles (roster plus group-granted), for the
        hosted worker's identity input, receipts and `/session`."""
        return EffectivePeople(self)

    def effective(self, subject: str, entry: Mapping[str, Any]) -> dict[str, Any]:
        """The person's roster roles plus the roles their groups grant, as last read from the
        workspace. Groups older than the verification window, or never read, grant nothing."""
        held = self._groups.get(subject)
        if not self._group_roles or held is None or held[1] <= self._clock():
            return dict(entry)
        extra = frozenset().union(*(self._group_roles.get(g, ()) for g in held[0]))
        roles = {*cast(list[str], entry["roles"]), *extra}
        return {**entry, "roles": sorted(roles)}

    def groups(self, actor: Actor) -> frozenset[str] | None:
        """The person's workspace group ids as last read, for entitlements (CONTRACT-035).
        None when they were never read or are too old. They outlive the verification by one
        more window, so a call admitted at its end is still decided; a new request re-reads
        them first."""
        held = self._groups.get(actor.subject)
        if held is None or held[1] + self._ttl <= self._clock():
            return None
        return held[0]

    def _granted(self, entry: Mapping[str, object], operation: str) -> bool:
        """Roles the application declares for an operation narrow it, and a declared policy is
        left to the worker's own check. An operation that declares neither is refused."""
        return may_call(self._grants, operation, cast(list[str], entry["roles"]))

    async def verified(self, actor: Actor, token: str | None) -> bool:
        """With a verifier: the token must belong to the forwarded person. Without one, true.

        A forged header cannot also bring a token the workspace attributes to that person.
        The result is cached by the token's hash, never the token. The person's groups ride
        in the same cache entry, so they are re-read when the verification is, and a person
        removed from a group loses its roles within `verification_ttl`."""
        if self._verifier is None:
            return True
        if token is None:
            return False
        key = hashlib.sha256(token.encode()).hexdigest()
        now = self._clock()
        cached = self._verified.get(key)
        if cached is None or cached[2] <= now:
            found = await self._verifier(token)
            if found is None:
                self._verified.pop(key, None)
                self._groups.pop(actor.subject, None)
                return False
            if len(self._verified) >= 1024:
                self._verified.clear()
            groups = found[2] if len(found) > 2 else None
            cached = (found[0], found[1], now + self._ttl, groups)
            self._verified[key] = cached
        entry = self.people[actor.subject]
        matches = (
            hmac.compare_digest(cached[1].encode(), str(entry["email"]).encode())
            and cached[0] == str(entry["id"]).split("@")[0]
        )
        if matches and cached[3] is not None:
            self._groups[actor.subject] = (cached[3], cached[2])
        else:
            self._groups.pop(actor.subject, None)
        return matches

    @contextmanager
    def bind(self, actor: Actor, request: Request) -> Generator[None]:
        """Hold this request's token for `actor` until the request ends."""
        tokens = request.headers.getlist(TOKEN_HEADER)
        with self.vault.hold(actor, tokens[0] if len(tokens) == 1 else None):
            yield

    @staticmethod
    def token_of(request: Request) -> str | None:
        tokens = request.headers.getlist(TOKEN_HEADER)
        if len(tokens) == 1 and _clean(tokens[0], MAX_TOKEN_BYTES):
            return tokens[0]
        return None


class EffectivePeople(Mapping[str, dict[str, Any]]):
    """A read-only view of the roster whose entries carry effective roles."""

    def __init__(self, identities: DatabricksPersonIdentities) -> None:
        self._identities = identities

    def __getitem__(self, subject: str) -> dict[str, Any]:
        return self._identities.effective(subject, self._identities.people[subject])

    def __iter__(self) -> Iterator[str]:
        return iter(self._identities.people)

    def __len__(self) -> int:
        return len(self._identities.people)


class DatabricksIdentities(DatabricksPersonIdentities):
    """The deployed Apps roster, including its optional job service principal."""

    def __init__(
        self,
        deployment: Deployment,
        verifier: TokenVerifier | None = None,
        *,
        verification_ttl: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        token_ceiling: float = CEILING_SECONDS,
    ) -> None:
        super().__init__(
            deployment.identities,
            deployment.grants,
            verifier,
            verification_ttl=verification_ttl,
            clock=clock,
            group_roles=deployment.group_roles,
            token_ceiling=token_ceiling,
        )
        self._worker = deployment.command is not None
        self._jobs = (
            None
            if deployment.jobs is None
            else JobIdentity(deployment, deployment.jobs)
        )
        self._companions = {c.principal: c.operations for c in deployment.companions}
        self._started: dict[str, str] = {}

    def companion_actor(self, companion: str) -> Actor:
        """The actor of a bound companion (SD-023) for a new start: a service actor whose
        session is the start's id. A new start replaces the last one's."""
        subject = f"companion:{companion}"
        if subject not in self._companions:
            raise ValueError(f"companion {companion} is not bound")
        self._started[subject] = secrets.token_hex(16)
        return Actor(subject, session=self._started[subject], kind="service")

    def batch_actor(self) -> Actor:
        """The service principal as a batch actor; the deployment must declare jobs."""
        if self._jobs is None:
            raise ValueError("deployment declares no jobs")
        return self._jobs.actor()

    async def check(self, actor: Actor, operation: str) -> bool:
        if actor.kind == "batch":
            return self._jobs is not None and await self._jobs.check(actor, operation)
        if actor.kind == "service":
            return self._companion_may(actor, operation)
        return await super().check(actor, operation)

    def _companion_may(self, actor: Actor, operation: str) -> bool:
        """This start's companion, an operation its release lists, and roles that pass."""
        listed = self._companions.get(actor.subject)
        started = self._started.get(actor.subject)
        entry = self.people.get(actor.subject)
        return (
            listed is not None
            and started is not None
            and entry is not None
            and actor.session is not None
            and hmac.compare_digest(actor.session.encode(), started.encode())
            and operation in listed
            and self._granted(entry, operation)
        )

    def _granted(self, entry: Mapping[str, object], operation: str) -> bool:
        # Only a prepared worker has the snapshot; elsewhere it is a name like any other.
        return (self._worker and operation == SNAPSHOT) or super()._granted(
            entry, operation
        )


__all__ = [
    "DatabricksIdentities",
    "DatabricksPersonIdentities",
    "EffectivePeople",
    "ForwardedPeople",
    "JobIdentity",
    "TokenVault",
    "TokenVerifier",
    "Verified",
    "ForwardedCredentials",
    "WorkspaceMe",
]
