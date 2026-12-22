"""May this person perform this action on this resource? Everything else is denied."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime

from batten.contracts import (
    Actor,
    ExecutionScope,
    Operation,
    OperationCall,
    OperationOutcome,
)

from ._values import (
    ALLOWED,
    ANY,
    EXCLUDED,
    NOT_ENTITLED,
    UNAVAILABLE,
    Decision,
    EntitlementRow,
    EntitlementSettings,
    EntitlementSource,
    check_operations,
)

_LOG = logging.getLogger("batten.entitlements")
Chain = tuple[tuple[str, str], ...]
Invoke = Callable[[OperationCall], Awaitable[OperationOutcome]]


class Entitlements:
    """One host's decisions. Nothing is kept between two of them, so a row that is added or
    removed takes effect at the next call."""

    def __init__(
        self,
        source: EntitlementSource,
        operations: Mapping[str, Operation],
        invoke: Invoke,
    ) -> None:
        check_operations(source.settings, operations)
        self._source, self._invoke = source, invoke

    @property
    def settings(self) -> EntitlementSettings:
        return self._source.settings

    async def decide(
        self,
        actor: Actor,
        action: str,
        kind: str,
        id: str,
        *,
        scope: ExecutionScope | None = None,
    ) -> Decision:
        """The decision for an authenticated `actor`. It never raises: a failure refuses.

        A batch actor is decided by its declared job grants, which the host has already
        checked, so it is allowed here and nothing is resolved. `scope` is the caller's own
        live scope, when the decision is part of a call that has one."""
        if actor.kind == "batch":
            return Decision(True, ALLOWED)
        chain: Chain = ()
        try:
            if kind not in self.settings.kinds or action not in self.settings.actions:
                return Decision(False, NOT_ENTITLED)
            found = await self._chain(actor, kind, id, scope)
            if found is None:
                return Decision(False, NOT_ENTITLED)
            chain = found
            reason = await self._judge(actor, action, chain)
            return Decision(reason == ALLOWED, reason, chain)
        except Exception as error:  # its text may hold a record's contents
            _LOG.warning("entitlement check failed: %s", type(error).__name__)
            return Decision(False, UNAVAILABLE, chain)

    async def _chain(
        self, actor: Actor, kind: str, id: str, scope: ExecutionScope | None
    ) -> Chain | None:
        """The resource and its parents, each read as the caller. None when the caller cannot
        read one of them: what is above it is then unknown, and may exclude them."""
        chain: list[tuple[str, str]] = []
        current: str | None = id
        declared = self.settings.kinds[kind]
        while current is not None:
            parent: str | None = None
            # A container at the top has nothing above it, so its child's record is enough.
            if declared.resolve and (declared.parent or not chain):
                answer = await self._invoke(
                    OperationCall(declared.resolve, {"id": current}, actor, scope=scope)
                )
                if answer.status in {"denied", "not_found"}:
                    return None
                found = _record(answer, declared.parent is not None)
                if found[0] != current:
                    return None  # the caller's spelling is not the record's id
                parent = found[1]
            chain.append((declared.id, current))
            if declared.parent is None:
                break
            declared, current = self.settings.kinds[declared.parent], parent
        return tuple(chain)

    async def _judge(self, actor: Actor, action: str, chain: Chain) -> str:
        """Subjects are typed pairs, so a person whose subject equals a group's id never
        matches that group's rows."""
        if actor.kind != "person":
            return NOT_ENTITLED
        groups = self._source.groups(actor)
        if groups is None:
            raise RuntimeError("the person's groups are not known")
        person = self._source.person(actor)
        subjects = {("person", person), *(("group", group) for group in groups)}
        rows = await self._source.rows(
            {subject for _, subject in subjects}, {ANY, *(id for _, id in chain)}
        )
        now, reason = datetime.now(UTC), NOT_ENTITLED
        for row in rows:
            if row.expires_at is not None and row.expires_at <= now:
                continue
            self._check(row)
            if (
                (row.subject_kind, row.subject) not in subjects
                or row.action not in {ANY, action}
                or not any(
                    row.resource_kind == kind and row.resource_id in {ANY, id}
                    for kind, id in chain
                )
            ):
                continue
            if row.effect == "deny":
                return EXCLUDED
            reason = ALLOWED
        return reason

    def _check(self, row: EntitlementRow) -> None:
        """A row with an undeclared value may be an exclusion with a misspelled name, so it
        refuses the call instead of being passed over."""
        if (
            row.subject_kind not in {"person", "group"}
            or row.resource_kind not in self.settings.kinds
            or row.action not in {ANY, *self.settings.actions}
            or row.effect not in {"allow", "deny"}
        ):
            raise ValueError("an entitlement row names an undeclared value")


def _record(answer: OperationOutcome, parented: bool) -> tuple[str, str | None]:
    """`{id, parent_id?}`. A kind with a parent must say which, or say null: leaving it out
    would hide an exclusion on the parent."""
    if answer.status != "succeeded":
        raise RuntimeError("resolve failed")
    id, parent = answer.result["id"], None
    if parented:
        parent = answer.result["parent_id"]
    if not isinstance(id, str) or not (parent is None or isinstance(parent, str)):
        raise TypeError("resolve did not return text ids")
    return id, parent
