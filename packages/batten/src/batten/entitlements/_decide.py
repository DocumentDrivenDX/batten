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
    PERSON_ID,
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
        except Exception as error:
            _LOG.warning("entitlement check failed: %s", type(error).__name__)
            return Decision(False, UNAVAILABLE, chain)

    async def _chain(
        self, actor: Actor, kind: str, id: str, scope: ExecutionScope | None
    ) -> Chain | None:
        chain: list[tuple[str, str]] = []
        current: str | None = id
        declared = self.settings.kinds[kind]
        while current is not None:
            parent: str | None = None
            if declared.resolve and (declared.parent or not chain):
                answer = await self._invoke(
                    OperationCall(declared.resolve, {"id": current}, actor, scope=scope)
                )
                if answer.status in {"denied", "not_found"}:
                    return None
                found = _record(answer, declared.parent is not None)
                if found[0] != current:
                    return None
                parent = found[1]
            chain.append((declared.id, current))
            if declared.parent is None:
                break
            declared, current = self.settings.kinds[declared.parent], parent
        return tuple(chain)

    async def _judge(self, actor: Actor, action: str, chain: Chain) -> str:
        if actor.kind != "person":
            return NOT_ENTITLED
        groups = self._source.groups(actor)
        if groups is None:
            raise RuntimeError("the person's groups are not known")
        person = self._source.person(actor)
        if person is None:
            raise RuntimeError("the person's id is not known")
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
        if (
            row.subject_kind not in {"person", "group"}
            or row.resource_kind not in self.settings.kinds
            or row.action not in {ANY, *self.settings.actions}
            or row.effect not in {"allow", "deny"}
            or (
                row.subject_kind == "person"
                and PERSON_ID.fullmatch(row.subject) is None
            )
        ):
            raise ValueError("an entitlement row names an undeclared value")


def _record(answer: OperationOutcome, parented: bool) -> tuple[str, str | None]:
    if answer.status != "succeeded":
        raise RuntimeError("resolve failed")
    id, parent = answer.result["id"], None
    if parented:
        parent = answer.result["parent_id"]
    if not isinstance(id, str) or not (parent is None or isinstance(parent, str)):
        raise TypeError("resolve did not return text ids")
    return id, parent
