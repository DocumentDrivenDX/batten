"""The approval desk's assistant declaration, fact and evaluation cases."""

from __future__ import annotations

from collections.abc import Mapping
from importlib.resources import files
from typing import Protocol

from batten.contracts import Actor, OperationOutcome

ALIAS = "assistant"
EVALS = "agent-evals.jsonl"
CASSETTE = "agent-evals.cassette.jsonl"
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
    "evals": EVALS,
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
    @property
    def actor(self) -> Actor: ...

    async def query(
        self, operation: str, inputs: Mapping[str, object] | None = None
    ) -> OperationOutcome: ...


async def awaiting_me(context: FactContext) -> bool:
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


def evaluation_cases() -> str:
    return files("approval_desk").joinpath(EVALS).read_text(encoding="utf-8")


def evaluation_cassette() -> str:
    return files("approval_desk").joinpath(CASSETTE).read_text(encoding="utf-8")
