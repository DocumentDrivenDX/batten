from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from ._policy import Envelope
from ._values import IDENTITIES, Decision, Event, Grant, PermissionsError, Request


@dataclass
class State:
    version: int = 0
    head: str = ""
    requests: dict[str, Request] = field(default_factory=dict)
    decisions: dict[str, list[Decision]] = field(default_factory=dict)
    decided: dict[str, Decision] = field(default_factory=dict)
    grants: dict[str, Grant] = field(default_factory=dict)
    granted: dict[str, str] = field(default_factory=dict)
    revoked: dict[str, str] = field(default_factory=dict)
    withdrawn: set[str] = field(default_factory=set)
    denied: set[str] = field(default_factory=set)
    envelopes: dict[str, Envelope] = field(default_factory=dict)
    versions: dict[str, int] = field(default_factory=dict)


def _s(body: Mapping[str, object], key: str) -> str:
    return str(body.get(key, ""))


def _m(body: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = body.get(key)
    return value if isinstance(value, Mapping) else {}


def _t(body: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = body.get(key)
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(str(v) for v in value)
    return ()


def _o(body: Mapping[str, object], key: str) -> str | None:
    value = body.get(key)
    return None if value is None else str(value)


def request_from(body: Mapping[str, object]) -> Request:
    return Request(
        _s(body, "id"),
        _s(body, "application"),
        _s(body, "revision"),
        _s(body, "artifact_sha256"),
        _s(body, "key"),
        _m(body, "params"),
        _s(body, "params_sha256"),
        body.get("required") is True,
        _s(body, "risk"),
        _s(body, "requested_by"),
        _s(body, "requested_at"),
        _t(body, "authors"),
        _s(body, "rationale"),
    )


def _identity(body: Mapping[str, object]) -> str:
    value = body.get("identity")
    if value not in IDENTITIES:
        raise PermissionsError("ledger_unavailable", "format")
    return str(value)


def decision_from(body: Mapping[str, object]) -> Decision:
    version = body.get("expected_version")
    return Decision(
        _s(body, "id"),
        _s(body, "request"),
        _s(body, "outcome"),
        _s(body, "approver"),
        _s(body, "role"),
        _s(body, "decided_at"),
        version if isinstance(version, int) else 0,
        _m(body, "conditions"),
        _o(body, "expires_at"),
        _s(body, "note"),
        _identity(body),
    )


def grant_from(body: Mapping[str, object]) -> Grant:
    return Grant(
        _s(body, "id"),
        _s(body, "request"),
        _m(body, "params"),
        _s(body, "valid_from"),
        _t(body, "decisions"),
        _o(body, "valid_until"),
    )


def apply(state: State, event: Event) -> None:
    body = event.body
    state.version, state.head = event.seq, event.hash
    state.versions[event.subject] = state.versions.get(event.subject, 0) + 1
    kind = event.kind
    if kind == "requested":
        request = request_from(_m(body, "request"))
        state.requests[request.id] = request
    elif kind == "decided":
        decision = decision_from(_m(body, "decision"))
        state.decided[decision.id] = decision
        state.decisions.setdefault(decision.request, []).append(decision)
        if decision.outcome == "deny":
            state.denied.add(decision.request)
    elif kind in {"granted", "carried"}:
        grant = grant_from(_m(body, "grant"))
        state.grants[grant.id] = grant
        state.granted[grant.request] = grant.id
    elif kind == "revoked":
        _identity(body)
        state.revoked[_s(body, "grant")] = _s(body, "reason")
    elif kind == "withdrawn":
        _identity(body)
        state.withdrawn.add(event.subject)
    elif kind == "envelope":
        raw = _m(body, "envelope")
        revision = raw.get("revision")
        item = Envelope(
            _s(raw, "id"),
            revision if isinstance(revision, int) else 0,
            _s(raw, "pattern"),
            _s(raw, "outcome"),
        )
        state.envelopes[item.id] = item


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


def status_of(state: State, request: str, now: datetime) -> str:
    if request in state.withdrawn:
        return "withdrawn"
    if request in state.denied:
        return "denied"
    ident = state.granted.get(request)
    if ident is None:
        return "pending"
    grant = state.grants[ident]
    if ident in state.revoked:
        return "revoked"
    if grant.valid_until is not None and moment(grant.valid_until) <= now:
        return "expired"
    return "approved"
