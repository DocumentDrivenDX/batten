from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from ._values import Approver, Request


@dataclass(frozen=True)
class Rule:
    roles: frozenset[str]
    approvers: int = 1
    lifetime_days: int | None = None


DEFAULT_RULES: Mapping[str, Rule] = {
    "routine": Rule(frozenset({"operator"})),
    "external": Rule(frozenset({"operator"}), 1, 90),
    "data": Rule(frozenset({"operator", "owner"})),
    "standing": Rule(frozenset({"operator"}), 1, 90),
    "credential": Rule(frozenset({"operator", "secret-owner"}), 2, 90),
}


@dataclass(frozen=True)
class Envelope:
    id: str
    revision: int
    pattern: str
    outcome: str


@dataclass(frozen=True)
class Policy:
    rules: Mapping[str, Rule] = field(default_factory=lambda: DEFAULT_RULES)
    max_open: int = 200

    def rule(self, risk: str) -> Rule:
        return self.rules[risk]


def holds(approver: Approver, request: Request, rule: Rule) -> str | None:
    for role in sorted(approver.roles):
        if role in rule.roles:
            return role
        if role.startswith("owner:") and "owner" in rule.roles:
            prefix = role[len("owner:") :]
            key = request.key
            if (
                key == prefix
                or key.startswith(prefix)
                and prefix.endswith(("/", "."))
                or key.startswith(f"{prefix}/")
            ):
                return role
    return None


def matching(
    envelopes: Mapping[str, Envelope], key: str, outcome: str
) -> Envelope | None:
    for item in sorted(envelopes.values(), key=lambda e: e.id):
        if item.outcome == outcome and fnmatchcase(key, item.pattern):
            return item
    return None
