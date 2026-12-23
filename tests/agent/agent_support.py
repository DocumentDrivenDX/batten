"""Fabricated approval-desk double and Tether composition for the agent unit tests.

The double keeps the desk's operation names, inputs and outcome shapes, and its idempotency:
a repeated key returns the recorded outcome; the same key with other inputs is refused.
The native tests run the real desk on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from approval_desk.agent import FACTS
from batten.agent import parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.model import AliasBinding, AliasSpec, Budget
from batten.runtime import Host, create_host
from batten.tether import (
    AgentBindingConfig,
    AgentRequest,
    AgentRuntime,
    Attributes,
    BattenProvider,
    Fact,
    TetherBackend,
    agent_store,
    declared_grants,
)
from tether.client import (
    AgentSpec,
    AuthzRequest,
    ClientHost,
    ClientLimits,
    ClientPorts,
    ClientSettings,
    Decision,
    ExecutionLimits,
    ModelExecutionLimits,
    ModelPort,
    Policy,
    ProvidedStorage,
    Provider,
    Tool,
)
from tether.client.postgres import PostgresResources, StorageLimits
from tether.client.testing import fabricated_model_context, fabricated_storage

Authorize = Callable[[AgentRequest], Awaitable[bool]]
ARTIFACT = ArtifactRef("approval-desk", "0" * 64)
OPERATIONS = (
    Operation("list", False, ("connection",)),
    Operation("get", False, ("get_many",)),
    Operation("submit", True),
    Operation("decide", True),
)
TOOLS: list[dict[str, object]] = [
    {
        "operation": "list",
        "description": "List the approval requests you can see.",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "operation": "get",
        "description": "Read one approval request by its id.",
        "schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "operation": "decide",
        "description": "Approve or reject a pending request; needs the reviewer's approval.",
        "always_ask": True,
        "schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "revision": {"type": "string"},
                "decision": {"type": "string", "enum": ["approved", "rejected"]},
            },
            "required": ["id", "revision", "decision"],
            "additionalProperties": False,
        },
    },
]


def agent_settings(**changes: object) -> dict[str, object]:
    agent: dict[str, object] = {
        "id": "desk-assistant",
        "version": "0.1.0",
        "title": "Approval desk assistant",
        "instructions": "Help the reviewer with fabricated approval requests.",
        "alias": "assistant",
        "tools": TOOLS,
        "max_steps": 6,
    }
    agent.update(changes)
    return {"agents": [agent]}


@dataclass
class Frames:
    """`Observations` that keep every frame for assertions."""

    items: list[tuple[str, str, str, str, bool]] = field(default_factory=list)

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.items.append((actor.subject, operation, invocation, status, mutation))

    def of(self, operation: str) -> list[tuple[str, str, str, str, bool]]:
        return [f for f in self.items if f[1] == operation]


class People:
    def __init__(self, subjects: Sequence[str]) -> None:
        self.subjects = set(subjects)

    async def check(self, actor: Actor, operation: str) -> bool:
        return actor.subject in self.subjects


class Desk:
    """`Execution` for list/get/submit/decide over fabricated rows."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, str]] = {}
        self.hidden: set[str] = set()
        self.calls: list[OperationCall] = []
        self.recorded: dict[str, tuple[Mapping[str, object], OperationOutcome]] = {}
        self.changes = 0

    async def prepare(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def add(self, owner: str, title: str, state: str = "pending") -> dict[str, str]:
        row = {
            "id": uuid.uuid4().hex,
            "owner": owner,
            "title": title,
            "state": state,
            "revision": uuid.uuid4().hex,
            "decided_by": "",
        }
        self.rows[row["id"]] = row
        return row

    def visible(self) -> list[dict[str, str]]:
        return [dict(r) for i, r in self.rows.items() if i not in self.hidden]

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        key = call.key or ""
        if call.key is not None and key in self.recorded:
            inputs, outcome = self.recorded[key]
            if dict(inputs) != dict(call.inputs):
                return OperationOutcome("invalid", key, {}, "key_conflict")
            return outcome
        outcome = self._apply(call)
        if call.key is not None:
            self.recorded[key] = (dict(call.inputs), outcome)
        return outcome

    def _apply(self, call: OperationCall) -> OperationOutcome:
        key = call.key or ""
        if call.operation == "list":
            return OperationOutcome(
                "succeeded", key, {"rows": self.visible(), "cursor": None}
            )
        if call.operation == "get":
            row = self.rows.get(str(call.inputs.get("id")))
            if row is None or row["id"] in self.hidden:
                return OperationOutcome("denied", key, {}, "DENIED")
            return OperationOutcome(
                "succeeded", key, {"rows": [dict(row)], "cursor": None}
            )
        if call.operation == "submit":
            self.add(call.actor.subject, str(call.inputs["title"]))
            self.changes += 1
            return OperationOutcome("succeeded", key, {"durability": "committed"})
        return self._decide(call)

    def _decide(self, call: OperationCall) -> OperationOutcome:
        key = call.key or ""
        row = self.rows.get(str(call.inputs.get("id")))
        if (
            row is None
            or row["state"] != "pending"
            or row["revision"] != call.inputs.get("revision")
            or row["owner"] == call.actor.subject
        ):
            return OperationOutcome("precondition_failed", key, {}, "stale_or_denied")
        row.update(
            state=str(call.inputs["decision"]),
            decided_by=call.actor.subject,
            revision=uuid.uuid4().hex,
        )
        self.changes += 1
        return OperationOutcome(
            "succeeded", key, {"recovered": False, "durability": "committed"}
        )


async def desk_host(desk: Desk, frames: Frames, people: Sequence[str]) -> Host:
    host = create_host(
        HostConfig(ARTIFACT, OPERATIONS, 8, 10.0),
        HostServices(People(people), frames, desk),
    )
    await host.start()
    assert await host.admit(ARTIFACT)
    return host


class AllowAll:
    async def authorize(self, request: AuthzRequest) -> Decision:
        return Decision(allowed=True, reason="allowed")


def limits() -> tuple[ClientLimits, ModelExecutionLimits]:
    return (
        ClientLimits(
            max_page_size=100,
            max_call_ids=8,
            max_read_bytes=1_048_576,
            max_lookup_entries=1_000,
            read_timeout_seconds=10,
            heartbeat_interval_seconds=15,
            shutdown_timeout_seconds=5,
            follower_queue_size=32,
            max_followers=8,
            max_active_turns=8,
            max_request_bytes=65_536,
        ),
        ModelExecutionLimits(
            max_response_bytes=65_536,
            max_tool_argument_bytes=16_384,
            max_attempts=1,
            request_timeout_seconds=10,
            max_retry_delay_seconds=0.01,
        ),
    )


@asynccontextmanager
async def client_host(
    model: ModelPort,
    specs: Sequence[AgentSpec],
    tools: Sequence[Tool],
    *,
    policy: Policy | None = None,
    providers: Sequence[Provider] | None = None,
) -> AsyncGenerator[ClientHost]:
    client_limits, model_limits = limits()
    context = fabricated_model_context()
    config = context["context_config"]
    fabricated = next(iter(config.limits.values()))
    config = config.model_copy(update={"limits": {"assistant": fabricated}})
    async with fabricated_storage() as storage:
        settings = ClientSettings(
            model=model,
            storage=storage,
            policy=policy or AllowAll(),
            client_limits=client_limits,
            model_limits=model_limits,
            context_config=config,
            estimator=context["estimator"],
            specs=tuple(specs),
            tools=tuple(tools),
            resume="off",
            default_spec=specs[0].id,
        )
        ports = ClientPorts(providers=tuple(providers or (BattenProvider(),)))
        host = await ClientHost.from_ports(settings, ports=ports)
        try:
            yield host
        finally:
            await host.aclose()


async def unhurried(work: Awaitable[object]) -> None:
    """Finish `work` however often the caller is cancelled, as a shielded write does. Tether
    cancels a model call more than once."""
    task = asyncio.ensure_future(work)
    while not task.done():
        with suppress(asyncio.CancelledError):
            await asyncio.shield(task)


def binding() -> AgentBindingConfig:
    client_limits, model_limits = limits()
    context = fabricated_model_context()
    config = context["context_config"]
    fabricated = next(iter(config.limits.values()))
    return AgentBindingConfig(
        context=config.model_copy(update={"limits": {"assistant": fabricated}}),
        estimator=context["estimator"],
        client_limits=client_limits,
        model_limits=model_limits,
        # The native desk's first query can be slow on a loaded runner; a fact or hook that
        # times out fails the step closed, which the tests would read as a refusal.
        execution_limits=ExecutionLimits(hook_timeout_seconds=30),
        fact_timeout_seconds=20,
    )


@asynccontextmanager
async def agent_runtime(
    host: Host,
    frames: Frames,
    model: ModelPort,
    settings: Mapping[str, object],
    *,
    guard: Callable[[str], Awaitable[bool]] | None = None,
    authorize: Authorize | None = None,
    facts: Mapping[str, Fact] | None = None,
    storage: ProvidedStorage | None = None,
    cap: int = 1024,
    attributes: Attributes | None = None,
    config: AgentBindingConfig | None = None,
    operations: Sequence[Operation] = OPERATIONS,
) -> AsyncGenerator[AgentRuntime]:
    config = config or binding()
    if storage is not None:
        config = replace(config, storage=storage)
    aliases = [AliasSpec("assistant", max_output_tokens=cap)]
    runtime = await AgentRuntime.open(
        host=host,
        application=ARTIFACT.id,
        operations=operations,
        settings=settings,
        model=ModelBindingConfig({
            "assistant": AliasBinding(
                "fabricated-model", TetherBackend(model), Budget(10**6)
            )
        }),
        aliases=aliases,
        capture=frames,
        binding=config,
        guard=guard or declared_grants(parse_agents(settings), aliases),
        facts=facts if facts is not None else FACTS,
        authorize=authorize,
        attributes=attributes,
    )
    try:
        yield runtime
    finally:
        await runtime.aclose()


class FileDesk(Desk):
    """The desk double with its rows, recorded outcomes and change count in a JSON file, so
    it survives the killed process in the restart test."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        if path.exists():
            data = json.loads(path.read_text())
            self.rows, self.changes = data["rows"], data["changes"]
            self.recorded = {
                key: (inputs, OperationOutcome(**outcome))
                for key, (inputs, outcome) in data["recorded"].items()
            }

    def save(self) -> None:
        recorded = {k: [dict(i), asdict(o)] for k, (i, o) in self.recorded.items()}
        data = {"rows": self.rows, "changes": self.changes, "recorded": recorded}
        self.path.write_text(json.dumps(data))

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        outcome = await super().invoke(call)
        self.save()
        return outcome


@asynccontextmanager
async def postgres_storage(
    conninfo: str, schema: str, *, lease_seconds: float = 1.0
) -> AsyncGenerator[PostgresResources]:
    """The runtime role's view of a provisioned store, with a short lease for the tests."""
    limits = StorageLimits(lease_seconds=lease_seconds)
    async with agent_store(conninfo, schema=schema, limits=limits) as resources:
        yield resources
