"""The approval desk's assistant (SD-010 section 3): its declaration and its fact.

It lists and reads requests, and offers `decide` only while a request awaits the signed-in
reviewer; `decide` always asks the reviewer first. The declaration is plain settings and the
fact reads only through the desk's own `list` operation, so this module imports no Tether;
`batten.tether` serves it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from batten.contracts import Actor, OperationOutcome

ALIAS = "assistant"
MODEL_SETTINGS: dict[str, object] = {
    "aliases": [{"id": ALIAS, "purpose": "Desk assistant", "max_output_tokens": 1024}]
}
_ID = {"type": "string"}
TOOLS: list[dict[str, object]] = [
    {
        "operation": "list",
        "description": "List the approval requests you can see, with id, owner, title, state and revision.",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "operation": "get",
        "description": "Read one approval request by its id.",
        "schema": {
            "type": "object",
            "properties": {"id": _ID},
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "operation": "decide",
        "description": (
            "Approve or reject a pending request someone else submitted. Pass its id, its "
            "current revision and the decision. The reviewer approves the call first."
        ),
        "always_ask": True,
        "schema": {
            "type": "object",
            "properties": {
                "id": _ID,
                "revision": _ID,
                "decision": {"type": "string", "enum": ["approved", "rejected"]},
            },
            "required": ["id", "revision", "decision"],
            "additionalProperties": False,
        },
    },
]
AGENT: dict[str, object] = {
    "id": "desk-assistant",
    "version": "0.1.0",
    "title": "Approval desk assistant",
    "instructions": (
        "You help a reviewer with the approval desk. Use the tools to list and read requests. "
        "Never guess an id or a revision: read them first. Answer briefly."
    ),
    "alias": ALIAS,
    "tools": TOOLS,
    "max_steps": 8,
    "approval": "manual",
    "states": [
        {"id": "review", "title": "Review requests", "tools": ["list", "get"]},
        {
            "id": "decide",
            "title": "A request awaits your decision",
            "when": ["awaiting_me"],
            "tools": ["list", "get", "decide"],
            "prompt": (
                "A pending request from someone else awaits this reviewer. You may propose a "
                "decision with `decide`; the reviewer approves it before it is made."
            ),
        },
    ],
}
SETTINGS: dict[str, object] = {"agents": [AGENT]}


class FactContext(Protocol):
    """The part of `batten.tether.FactContext` this fact uses."""

    @property
    def actor(self) -> Actor: ...

    async def query(
        self, operation: str, inputs: Mapping[str, object] | None = None
    ) -> OperationOutcome: ...


async def awaiting_me(context: FactContext) -> bool:
    """True when a request in state `pending`, owned by someone else, is visible to the
    session's actor. It reads through `list` as that actor, so the desk's row policy holds."""
    outcome = await context.query("list")
    if outcome.status != "succeeded":
        raise RuntimeError(outcome.code or outcome.status)
    rows = outcome.result.get("rows")
    if not isinstance(rows, list):
        raise RuntimeError("unexpected rows")
    subject = context.actor.subject
    return any(
        isinstance(row, Mapping)
        and row.get("state") == "pending"
        and row.get("owner") != subject
        for row in rows
    )


FACTS = {"awaiting_me": awaiting_me}
