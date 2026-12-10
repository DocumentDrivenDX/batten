"""Permission requests, decisions, grants and events (CONTRACT-027)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

CODES = frozenset({
    "permission_pending",
    "permission_denied",
    "permission_revoked",
    "permission_expired",
    "permission_unbound",
    "approval_self",
    "approval_insufficient",
    "approval_conflict",
    "request_limit",
    "ledger_unavailable",
    "unknown_request",
    "invalid_request",
})
RISKS = ("routine", "external", "data", "standing", "credential")
KEY = re.compile(r"[a-z][a-z0-9-]*/[a-z][a-z0-9-]*/[^\s]+")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}")
MAX_TEXT = 1000


class PermissionsError(Exception):
    """A refusal with a stable code from CONTRACT-027's table. An unknown code reads as
    `permission_denied`."""

    def __init__(self, code: str, detail: str = "") -> None:
        code = code if code in CODES else "permission_denied"
        super().__init__(code)
        self.code, self.detail = code, detail


def canonical(value: object) -> str:
    """Sorted-key, no-space JSON; NaN and non-JSON values are refused."""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise PermissionsError("invalid_request", "not JSON") from None


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def inert(text: str) -> str:
    """Author text is shown, never interpreted: control characters out, length capped."""
    clean = "".join(c for c in text if c.isprintable() or c in "\n\t")
    return clean[:MAX_TEXT]


@dataclass(frozen=True)
class Draft:
    """What a capability asks for, before it is stamped with an application and revision."""

    key: str
    params: Mapping[str, object]
    required: bool
    risk: str
    rationale: str = ""


@dataclass(frozen=True)
class Request:
    id: str
    application: str
    revision: str
    artifact_sha256: str
    key: str
    params: Mapping[str, object]
    params_sha256: str
    required: bool
    risk: str
    requested_by: str
    requested_at: str
    authors: tuple[str, ...] = ()
    rationale: str = ""


@dataclass(frozen=True)
class Decision:
    id: str
    request: str
    outcome: str
    approver: str
    role: str
    decided_at: str
    expected_version: int
    conditions: Mapping[str, object] = field(default_factory=dict)
    expires_at: str | None = None
    note: str = ""


@dataclass(frozen=True)
class Grant:
    id: str
    request: str
    params: Mapping[str, object]
    valid_from: str
    decisions: tuple[str, ...]
    valid_until: str | None = None


@dataclass(frozen=True)
class Event:
    seq: int
    at: str
    kind: str
    subject: str
    actor: str
    body: Mapping[str, object]
    previous_hash: str
    hash: str


@dataclass(frozen=True)
class Approver:
    """A host-verified identity and the roles it holds (`operator`, `secret-owner`,
    `owner:<key prefix>`)."""

    subject: str
    roles: frozenset[str] = frozenset()


def make_request(
    application: str,
    revision: str,
    artifact_sha256: str,
    draft: Draft,
    requested_by: str,
    authors: Sequence[str],
    at: str,
) -> Request:
    """Validate a draft and stamp it. The ID is the digest of the application, artifact, key
    and parameters, so submitting the same ask twice is the same request."""
    if KEY.fullmatch(draft.key) is None or draft.risk not in RISKS:
        raise PermissionsError("invalid_request", "key or risk")
    for name in (application, revision, requested_by):
        if NAME.fullmatch(name) is None:
            raise PermissionsError("invalid_request", "name")
    if len(artifact_sha256) != 64 or set(artifact_sha256) - set("0123456789abcdef"):
        raise PermissionsError("invalid_request", "artifact")
    params = json.loads(canonical(dict(draft.params)))
    params_sha = digest(params)
    ident = digest([application, artifact_sha256, draft.key, params_sha])
    return Request(
        ident,
        application,
        revision,
        artifact_sha256,
        draft.key,
        params,
        params_sha,
        draft.required,
        draft.risk,
        requested_by,
        at,
        tuple(authors),
        inert(draft.rationale),
    )


def narrows(params: Mapping[str, object], conditions: Mapping[str, object]) -> bool:
    """Conditions may only reduce what was asked: a list to a subset, a number to a lower or
    equal one, anything else to itself. An unknown key, or a widening, is refused."""
    for name, value in conditions.items():
        if name not in params:
            return False
        before = params[name]
        if isinstance(before, list) and isinstance(value, list):
            if not set(map(canonical, value)) <= set(map(canonical, before)):
                return False
        elif isinstance(before, (int, float)) and not isinstance(before, bool):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value > before
            ):
                return False
        elif value != before:
            return False
    return True
