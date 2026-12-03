"""Adapter from an Arras `Ontology` session to `batten.ontology.Backend`.

Duck-typed: it imports no Arras module. `session_for(actor)` returns that person's
`arras.Ontology` (from `Arras.session(principal)`), so every call runs with the person's
own credential and Batten keeps no service identity. Arras is synchronous; calls run in
worker threads.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

from batten.contracts import Actor
from batten.ontology import OntologyError, Receipt, Rows

CODES = {
    "Refused": "permission_denied",
    "PolicyRefused": "permission_denied",
    "Invalid": "invalid_request",
    "PreconditionFailed": "precondition_failed",
    "Conflict": "precondition_failed",
    "Unsupported": "invalid_request",
    "Unavailable": "unavailable",
    "NotYetCurrent": "unavailable",
}


def _translate(error: Exception, item: str) -> OntologyError:
    code = CODES.get(type(error).__name__)
    if code is None:
        # Not an Arras error we know: say nothing about it.
        return OntologyError("unavailable", item)
    return OntologyError(code, item)


class ArrasBackend:
    def __init__(self, session_for: Callable[[Actor], Any]) -> None:
        self._session_for = session_for

    async def read(
        self,
        actor: Actor,
        module: str,
        statement: str,
        params: Mapping[str, object],
        *,
        limit: int,
        consistency: str,
    ) -> Rows:
        def run() -> Any:
            return self._session_for(actor).query(
                module, statement, dict(params), limit=limit, consistency=consistency
            )

        try:
            answer = await asyncio.to_thread(run)
        except Exception as error:
            raise _translate(error, module) from None
        freshness = answer.freshness
        return Rows(
            tuple(column.name for column in answer.columns),
            tuple(dict(row) for row in answer.rows),
            bool(answer.truncated),
            str(freshness.backend),
            str(freshness.as_of.value),
            str(freshness.consistency),
        )

    async def invoke(
        self,
        actor: Actor,
        action: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
    ) -> Receipt:
        def run() -> Any:
            return self._session_for(actor).invoke(
                action, dict(inputs), idempotency_key=key
            )

        try:
            receipt = await asyncio.to_thread(run)
        except Exception as error:
            raise _translate(error, action) from None
        return Receipt(
            str(receipt.action),
            int(receipt.created),
            int(receipt.updated),
            int(receipt.deleted),
            int(receipt.linked),
            int(receipt.unlinked),
            str(receipt.token),
            bool(receipt.replayed),
        )


__all__ = ["ArrasBackend"]
