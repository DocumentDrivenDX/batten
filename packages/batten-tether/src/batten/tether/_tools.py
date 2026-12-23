"""Declared operations as Tether tools (CONTRACT-032)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, ClassVar, Literal, Protocol

from batten.agent import AgentDeclaration, AgentError, ToolEntry
from batten.contracts import Operation, OperationCall, OperationOutcome, surfaced
from batten.model import schema_valid
from pydantic import BaseModel, ConfigDict, JsonValue, model_validator

from tether.client import ToolContext

from ._identity import host_credential

BATTEN_TOOL_NAMESPACE = uuid.UUID("6f1f6c0e-3b1d-5c43-9a55-0b8a7d2f4e10")
REFUSALS = frozenset({"denied", "invalid", "not_found", "precondition_failed"})


class InvokingHost(Protocol):
    async def invoke_scoped(self, call: OperationCall) -> OperationOutcome: ...


@dataclass(frozen=True)
class SessionRef:
    id: str


class OutcomeUncertain(Exception):
    """An effectful call whose outcome the host could not confirm; raising it leaves an
    unresolved effect that is not retried."""


def tool_key(application: str, session_id: str, invocation_id: str) -> str:
    name = f"{application}\n{session_id}\n{invocation_id}"
    return uuid.uuid5(BATTEN_TOOL_NAMESPACE, name).hex


class SchemaArguments(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)
    declared_schema: ClassVar[Mapping[str, object]] = {"type": "object"}

    @model_validator(mode="before")
    @classmethod
    def _declared(cls, value: Any) -> Any:
        if not isinstance(value, dict) or not schema_valid(value, cls.declared_schema):
            raise ValueError("invalid_arguments")
        return value

    @classmethod
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return json.loads(json.dumps(cls.declared_schema))


def arguments_model(entry: ToolEntry) -> type[SchemaArguments]:
    return type(
        f"{entry.name.title().replace('_', '')}Arguments",
        (SchemaArguments,),
        {"declared_schema": dict(entry.schema), "__module__": __name__},
    )


def result_text(outcome: OperationOutcome, mutation: bool) -> str:
    if outcome.status == "succeeded":
        return json.dumps(dict(outcome.result), sort_keys=True, separators=(",", ":"))
    if outcome.status in REFUSALS:
        return f"{outcome.status}: {outcome.code or outcome.status}"
    if outcome.status == "uncertain" and mutation:
        raise OutcomeUncertain("uncertain")
    return "uncertain" if outcome.status == "uncertain" else "unavailable"


class OperationTool:
    model_visible = True
    replay: Literal["safe", "unsafe"] = "safe"
    timeout_seconds: float | None = None
    definition_hash: str | None = None
    requires: frozenset[str] = frozenset()
    version = "1"

    def __init__(
        self,
        host: InvokingHost,
        application: str,
        entry: ToolEntry,
        operation: Operation,
    ) -> None:
        self._host, self._application = host, application
        self.entry, self.operation = entry, operation
        self.name, self.description = entry.name, entry.description
        self.always_ask = entry.always_ask
        self.effect: Literal["read_only", "effectful"] = (
            "effectful" if operation.mutation else "read_only"
        )
        self.input_model: type[BaseModel] = arguments_model(entry)
        self.traits: dict[str, JsonValue] = {"batten.operation": operation.id}

    def asks_first(self, ctx: ToolContext, args: BaseModel) -> bool:
        return self.always_ask

    async def run(self, ctx: ToolContext, args: BaseModel) -> str:
        credential = host_credential(ctx.actor)
        if credential is None:
            return "denied: unauthenticated"
        session = ctx.capability(SessionRef)
        mutation = self.operation.mutation
        call = OperationCall(
            operation=self.operation.id,
            inputs=args.model_dump(mode="json"),
            actor=credential.actor,
            key=tool_key(self._application, session.id, ctx.invocation_id)
            if mutation
            else None,
        )
        with surfaced("tether"):
            outcome = await self._host.invoke_scoped(call)
        return result_text(outcome, mutation)


def operation_tools(
    agents: Sequence[AgentDeclaration],
    operations: Sequence[Operation],
    host: InvokingHost,
    application: str,
) -> tuple[OperationTool, ...]:
    by_id = {op.id: op for op in operations}
    found: dict[str, OperationTool] = {}
    for agent in agents:
        for entry in agent.tools:
            operation = by_id.get(entry.operation)
            if operation is None:
                raise AgentError("invalid_declaration", "operation")
            if operation.person_only:
                raise AgentError("invalid_declaration", "person_only")
            asks = entry.always_ask or (
                operation.mutation and agent.approval == "manual"
            )
            entry = replace(entry, always_ask=asks)
            existing = found.get(entry.name)
            if existing is not None and existing.entry != entry:
                raise AgentError("invalid_declaration", "tools")
            found.setdefault(
                entry.name, OperationTool(host, application, entry, operation)
            )
    return tuple(found.values())
