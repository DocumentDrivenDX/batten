from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import TypeVar

from ._emit import Emitter, chain
from ._policy import Envelope, Policy, Rule, holds, matching
from ._principal import fold_principal
from ._project import State, apply, moment, status_of
from ._store import Store
from ._values import (
    IDENTITIES,
    Approver,
    Decision,
    Draft,
    Event,
    Grant,
    PermissionsError,
    Request,
    check_conditions,
    inert,
    make_request,
)
from ._view import GrantSet, Item, Listed, Pending

R = TypeVar("R")
Clock = Callable[[], datetime]
BATCH = 500

ENFORCED_CONDITIONS: Mapping[str, frozenset[str]] = {
    "governed/table/": frozenset({"columns"}),
    "egress/host/": frozenset({"methods"}),
    "egress/public/": frozenset({"per_minute"}),
}


def _enforced(key: str) -> frozenset[str]:
    return next(
        (v for k, v in ENFORCED_CONDITIONS.items() if key.startswith(k)), frozenset()
    )


def _unenforced(request: Request, grant: Grant) -> tuple[str, ...]:
    asked, granted = request.params, grant.params
    changed = {
        name
        for name in {*asked, *granted}
        if name not in asked or name not in granted or asked[name] != granted[name]
    }
    return tuple(sorted(changed - _enforced(request.key)))


def _now() -> datetime:
    return datetime.now(UTC)


class Ledger:
    def __init__(
        self,
        store: Store,
        policy: Policy = Policy(),
        clock: Clock = _now,
    ) -> None:
        self._store, self._policy, self._clock = store, policy, clock
        self._state = State()

    @property
    def policy(self) -> Policy:
        return self._policy

    def _apply_new(self, events: Sequence[Event]) -> None:
        for event in events:
            if event.seq <= self._state.version:
                continue
            if event.seq != self._state.version + 1 or not chain(
                [event], self._state.head
            ):
                raise PermissionsError("ledger_unavailable", "integrity")
            apply(self._state, event)

    async def _load(self) -> None:
        try:
            while True:
                batch = await self._store.read(self._state.version, BATCH)
                self._apply_new(batch)
                if len(batch) < BATCH:
                    return
        except PermissionsError:
            raise
        except Exception:
            raise PermissionsError("ledger_unavailable") from None

    async def _commit(self, plan: Callable[[State, Emitter], R]) -> R:
        for _ in range(5):
            await self._load()
            emit = Emitter(self._state, self._clock().isoformat())
            result = plan(self._state, emit)
            if not emit.events:
                return result
            try:
                await self._store.append(self._state.version, emit.events)
            except PermissionsError as error:
                if error.code == "approval_conflict":
                    continue
                raise
            except Exception:
                raise PermissionsError("ledger_unavailable") from None
            self._apply_new(emit.events)
            return result
        raise PermissionsError("approval_conflict")

    def _status(self, state: State, request: str) -> str:
        return status_of(state, request, self._clock())

    async def submit(
        self,
        application: str,
        revision: str,
        artifact_sha256: str,
        drafts: Sequence[Draft],
        *,
        requested_by: str,
        authors: Sequence[str] = (),
        carry: bool = False,
    ) -> tuple[Request, ...]:
        at = self._clock().isoformat()
        people = (requested_by, *authors)
        requests = tuple(
            make_request(
                application, revision, artifact_sha256, d, requested_by, people, at
            )
            for d in drafts
        )
        if len({r.key for r in requests}) != len(requests):
            raise PermissionsError("invalid_request", "duplicate key")

        def plan(state: State, emit: Emitter) -> tuple[Request, ...]:
            fresh = [r for r in requests if r.id not in state.requests]
            open_now = [
                r
                for r in state.requests.values()
                if r.application == application
                and self._status(state, r.id) == "pending"
            ]
            if len(open_now) + len(fresh) > self._policy.max_open:
                raise PermissionsError("request_limit")
            for r in fresh:
                emit.add("requested", r.id, requested_by, {"request": asdict(r)})
                self._auto(state, emit, r, carry)
            keep = {r.id for r in requests}
            for old in open_now:
                if old.id not in keep:
                    emit.add("withdrawn", old.id, requested_by, {"identity": "policy"})
            return requests

        return await self._commit(plan)

    def _lifetime(self, rule: Rule, expires: str | None) -> str | None:
        limits = [moment(expires)] if expires else []
        if rule.lifetime_days is not None:
            limits.append(self._clock() + timedelta(days=rule.lifetime_days))
        return min(limits).isoformat() if limits else None

    def _auto(self, state: State, emit: Emitter, r: Request, carry: bool) -> None:
        rule = self._policy.rule(r.risk)
        refuse = matching(state.envelopes, r.key, "deny")
        allow = matching(state.envelopes, r.key, "approve")
        before = self._carried(state, r) if carry else None
        if refuse is not None:
            self._policy_decision(emit, r, refuse, "deny", rule)
        elif before is not None:
            grant = {
                "id": f"grant-{r.id[:16]}",
                "request": r.id,
                "params": dict(state.grants[before].params),
                "valid_from": self._clock().isoformat(),
                "decisions": list(state.grants[before].decisions),
                "valid_until": state.grants[before].valid_until,
            }
            emit.add("carried", r.id, "policy:carry", {"grant": grant, "from": before})
        elif allow is not None and r.risk != "credential":
            self._policy_decision(emit, r, allow, "approve", rule)

    def _carried(self, state: State, r: Request) -> str | None:
        for old in state.requests.values():
            same = old.application == r.application and old.revision != r.revision
            if same and old.key == r.key and old.params_sha256 == r.params_sha256:
                if self._status(state, old.id) != "approved":
                    continue
                grant = state.grants[state.granted[old.id]]
                if not _unenforced(old, grant):
                    return grant.id
        return None

    def _policy_decision(
        self, emit: Emitter, r: Request, env: Envelope, outcome: str, rule: Rule
    ) -> None:
        who = f"policy:{env.id}@{env.revision}"
        decision = Decision(
            f"auto-{r.id[:16]}",
            r.id,
            outcome,
            who,
            "policy",
            self._clock().isoformat(),
            1,
            {},
            None,
            "envelope",
            "policy",
        )
        emit.add("decided", r.id, who, {"decision": asdict(decision)})
        if outcome == "approve":
            self._grant(emit, r, [decision], dict(r.params), rule)

    def _grant(
        self,
        emit: Emitter,
        r: Request,
        approvals: Sequence[Decision],
        params: Mapping[str, object],
        rule: Rule,
    ) -> None:
        expiry = [d.expires_at for d in approvals if d.expires_at]
        until = self._lifetime(rule, min(expiry) if expiry else None)
        grant = {
            "id": f"grant-{r.id[:16]}",
            "request": r.id,
            "params": dict(params),
            "valid_from": self._clock().isoformat(),
            "decisions": [d.id for d in approvals],
            "valid_until": until,
        }
        emit.add("granted", r.id, approvals[-1].approver, {"grant": grant})

    def _authorize(self, request: Request, approver: Approver) -> str:
        if approver.identity not in IDENTITIES:
            raise PermissionsError("invalid_request", "identity")
        if fold_principal(approver.subject) in {
            fold_principal(name) for name in (request.requested_by, *request.authors)
        }:
            raise PermissionsError("approval_self")
        role = holds(approver, request, self._policy.rule(request.risk))
        if role is None:
            raise PermissionsError("approval_insufficient")
        return role

    async def decide(
        self,
        request: str,
        outcome: str,
        approver: Approver,
        *,
        decision_id: str,
        expected_version: int,
        conditions: Mapping[str, object] | None = None,
        expires_at: str | None = None,
        note: str = "",
    ) -> str:
        if outcome not in {"approve", "deny"}:
            raise PermissionsError("invalid_request", "outcome")

        def plan(state: State, emit: Emitter) -> str:
            req = state.requests.get(request)
            if req is None:
                raise PermissionsError("unknown_request")
            if decision_id in state.decided:
                if state.decided[decision_id].request != request:
                    raise PermissionsError("approval_conflict")
                return self._status(state, request)
            role = self._authorize(req, approver)
            return self._record(
                state,
                emit,
                req,
                approver,
                role,
                (
                    outcome,
                    decision_id,
                    expected_version,
                    conditions or {},
                    expires_at,
                    note,
                ),
            )

        return await self._commit(plan)

    def _record(
        self,
        state: State,
        emit: Emitter,
        req: Request,
        approver: Approver,
        role: str,
        raw: tuple[str, str, int, Mapping[str, object], str | None, str],
    ) -> str:
        outcome, ident, version, conditions, expires, note = raw
        previous = state.decisions.get(req.id, [])
        if (
            self._status(state, req.id) != "pending"
            or state.versions.get(req.id, 0) != version
        ):
            raise PermissionsError("approval_conflict")
        if fold_principal(approver.subject) in {
            fold_principal(d.approver) for d in previous
        }:
            raise PermissionsError("approval_conflict")
        current = self._narrowed(req, previous)
        if (
            outcome == "approve"
            and matching(state.envelopes, req.key, "deny") is not None
        ):
            raise PermissionsError("permission_denied")
        allowed = _enforced(req.key)
        check_conditions(allowed, current, conditions)
        if expires is not None and moment(expires) <= self._clock():
            raise PermissionsError("invalid_request", "expiry")
        decision = Decision(
            ident,
            req.id,
            outcome,
            approver.subject,
            role,
            self._clock().isoformat(),
            version,
            dict(conditions),
            expires,
            inert(note),
            approver.identity,
        )
        emit.add("decided", req.id, approver.subject, {"decision": asdict(decision)})
        if outcome == "deny":
            return "denied"
        approvals = [d for d in previous if d.outcome == "approve"] + [decision]
        rule = self._policy.rule(req.risk)
        if len({fold_principal(d.approver) for d in approvals}) < rule.approvers:
            return "pending"
        if any(
            not set(d.conditions) <= allowed for d in previous if d.outcome == "approve"
        ):
            raise PermissionsError("invalid_request", "condition is not enforced")
        self._grant(emit, req, approvals, {**current, **conditions}, rule)
        return "approved"

    @staticmethod
    def _narrowed(req: Request, decisions: Sequence[Decision]) -> dict[str, object]:
        params = dict(req.params)
        for d in decisions:
            if d.outcome == "approve":
                params.update(d.conditions)
        return params

    async def revoke(self, grant: str, reason: str, approver: Approver) -> None:

        def plan(state: State, emit: Emitter) -> None:
            found = state.grants.get(grant)
            if found is None:
                raise PermissionsError("unknown_request")
            req = state.requests[found.request]
            if approver.identity not in IDENTITIES:
                raise PermissionsError("invalid_request", "identity")
            if "operator" not in approver.roles:
                self._authorize(req, approver)
            if grant in state.revoked:
                return
            body = {
                "grant": grant,
                "reason": inert(reason),
                "identity": approver.identity,
            }
            emit.add("revoked", req.id, approver.subject, body)

        await self._commit(plan)

    async def withdraw(self, request: str, by: str, identity: str = "policy") -> None:
        if identity not in IDENTITIES:
            raise PermissionsError("invalid_request", "identity")

        def plan(state: State, emit: Emitter) -> None:
            if request not in state.requests:
                raise PermissionsError("unknown_request")
            if self._status(state, request) == "pending":
                emit.add("withdrawn", request, by, {"identity": identity})

        await self._commit(plan)

    async def add_envelope(
        self, ident: str, pattern: str, outcome: str, approver: Approver
    ) -> Envelope:
        if "operator" not in approver.roles:
            raise PermissionsError("approval_insufficient")
        if outcome not in {"approve", "deny"} or not pattern or not ident:
            raise PermissionsError("invalid_request", "envelope")

        def plan(state: State, emit: Emitter) -> Envelope:
            earlier = state.envelopes.get(ident)
            env = Envelope(
                ident, (earlier.revision if earlier else 0) + 1, pattern, outcome
            )
            emit.add(
                "envelope",
                f"envelope:{ident}",
                approver.subject,
                {"envelope": asdict(env)},
            )
            return env

        return await self._commit(plan)

    def _items(self, state: State, application: str, revision: str) -> tuple[Item, ...]:
        found: dict[str, Item] = {}
        for r in state.requests.values():
            if r.application != application or r.revision != revision:
                continue
            status = self._status(state, r.id)
            if status == "withdrawn":
                continue
            ident = state.granted.get(r.id)
            until = state.grants[ident].valid_until if ident else None
            params = state.grants[ident].params if ident else r.params
            found[r.key] = Item(r.key, r.required, status, r.id, until, params)
        return tuple(sorted(found.values(), key=lambda i: i.key))

    async def grants(self, application: str, revision: str) -> GrantSet:
        await self._load()
        return GrantSet(
            self._state.version, self._items(self._state, application, revision)
        )

    async def key_status(self, application: str, revision: str, key: str) -> str:
        return (await self.grants(application, revision)).status(key)

    async def pending(self, approver: Approver) -> tuple[Pending, ...]:
        await self._load()
        state, found = self._state, []
        for r in state.requests.values():
            rule = self._policy.rule(r.risk)
            if (
                self._status(state, r.id) != "pending"
                or holds(approver, r, rule) is None
            ):
                continue
            before = self._before(state, r)
            found.append(Pending(r, state.versions.get(r.id, 0), before))
        return tuple(sorted(found, key=lambda p: p.request.requested_at))

    async def listing(self, application: str | None = None) -> tuple[Listed, ...]:
        await self._load()
        state, found = self._state, []
        for r in state.requests.values():
            if application is not None and r.application != application:
                continue
            ident = state.granted.get(r.id)
            grant = state.grants[ident] if ident else None
            until = grant.valid_until if grant else None
            unenforced = _unenforced(r, grant) if grant else ()
            status, version = self._status(state, r.id), state.versions.get(r.id, 0)
            decisions = tuple(state.decisions.get(r.id, ()))
            found.append(
                Listed(r, status, version, ident, until, unenforced, decisions)
            )
        return tuple(sorted(found, key=lambda x: x.request.requested_at))

    def _before(self, state: State, r: Request) -> Mapping[str, object] | None:
        for old in state.requests.values():
            if old.application == r.application and old.revision != r.revision:
                if old.key == r.key and self._status(state, old.id) == "approved":
                    return state.grants[state.granted[old.id]].params
        return None

    async def events(self, after: int = 0, limit: int = 100) -> Sequence[Event]:
        try:
            return await self._store.read(after, limit)
        except PermissionsError:
            raise
        except Exception:
            raise PermissionsError("ledger_unavailable") from None

    async def verify(self) -> bool:
        head, after = "", 0
        while True:
            batch = await self._store.read(after, BATCH)
            if not chain(batch, head):
                return False
            if len(batch) < BATCH:
                return True
            head, after = batch[-1].hash, batch[-1].seq


__all__ = ["Ledger"]
