"""The agent workflow declaration (CONTRACT-033) and its tool entries (CONTRACT-032).

Pure data and validation: nothing here imports Tether. `batten.tether` turns a declaration
into a Tether `AgentSpec`, tools and the state provider.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from batten.contracts import Operation
from batten.model import schema_supported

AGENT_ID = re.compile(r"[a-z][a-z0-9-]{0,62}")
TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
STATE_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
FACT_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?")
MAX_STATES = 8
MAX_DESCRIPTION_BYTES = 1024
MAX_STEPS_CEILING = 64
HOST_INPUTS = frozenset({"actor", "scope"})
AGENT_KEYS = frozenset({
    "id",
    "version",
    "title",
    "instructions",
    "alias",
    "tools",
    "max_steps",
    "approval",
    "roles",
    "states",
    "evals",
    "ext",
})
TOOL_KEYS = frozenset({"operation", "name", "description", "schema", "always_ask"})
STATE_KEYS = frozenset({"id", "title", "when", "tools", "prompt"})


class AgentError(Exception):
    """`invalid_declaration` or `unknown_fact`; `detail` names a key, never a value."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class ToolEntry:
    """One operation offered to the model, with the description and schema it needs."""

    operation: str
    name: str
    description: str
    schema: Mapping[str, object]
    always_ask: bool = False


@dataclass(frozen=True)
class StateSpec:
    id: str
    title: str
    when: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    prompt: str = ""


@dataclass(frozen=True)
class AgentDeclaration:
    id: str
    version: str
    title: str
    instructions: str
    alias: str
    tools: tuple[ToolEntry, ...]
    max_steps: int = 20
    approval: str = "auto"
    roles: tuple[str, ...] = ()
    states: tuple[StateSpec, ...] = ()
    evals: str | None = None
    ext: Mapping[str, object] = field(default_factory=lambda: dict[str, object]())

    def tool(self, name: str) -> ToolEntry | None:
        return next((t for t in self.tools if t.name == name), None)

    @property
    def facts(self) -> frozenset[str]:
        return frozenset(f for s in self.states for f in s.when)


def _fail(detail: str) -> AgentError:
    return AgentError("invalid_declaration", detail)


def _text(item: Mapping[str, object], key: str, maximum: int, default: str = "") -> str:
    value = item.get(key, default)
    if not isinstance(value, str) or not 1 <= len(value) <= maximum:
        raise _fail(key)
    return value


def _names(value: object, pattern: re.Pattern[str], detail: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _fail(detail)
    found = tuple(value)
    if not all(isinstance(v, str) and pattern.fullmatch(v) for v in found):
        raise _fail(detail)
    if len(set(found)) != len(found):
        raise _fail(detail)
    return tuple(str(v) for v in found)


def _schema(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or value.get("type") != "object":
        raise _fail("schema")
    if not schema_supported(value):
        raise _fail("schema")
    properties = value.get("properties", {})
    if not isinstance(properties, Mapping) or HOST_INPUTS & set(properties):
        raise _fail("schema")
    return dict(value)


def _tool(item: object) -> ToolEntry:
    if not isinstance(item, Mapping) or not set(item) <= TOOL_KEYS:
        raise _fail("tools")
    operation = item.get("operation")
    if not isinstance(operation, str) or not operation:
        raise _fail("operation")
    name = item.get("name", operation)
    if not isinstance(name, str) or TOOL_NAME.fullmatch(name) is None:
        raise _fail("name")
    description = item.get("description")
    if not isinstance(description, str) or not description:
        raise _fail("description")
    if len(description.encode()) > MAX_DESCRIPTION_BYTES:
        raise _fail("description")
    always_ask = item.get("always_ask", False)
    if not isinstance(always_ask, bool):
        raise _fail("always_ask")
    return ToolEntry(
        operation, name, description, _schema(item.get("schema")), always_ask
    )


def parse_tool_entry(item: object) -> ToolEntry:
    """One tool entry (CONTRACT-032), for a surface that declares tools apart from an agent."""
    return _tool(item)


def _state(item: object) -> StateSpec:
    if not isinstance(item, Mapping) or not set(item) <= STATE_KEYS:
        raise _fail("states")
    ident = item.get("id")
    if not isinstance(ident, str) or STATE_ID.fullmatch(ident) is None:
        raise _fail("states.id")
    prompt = item.get("prompt", "")
    if not isinstance(prompt, str):
        raise _fail("states.prompt")
    return StateSpec(
        ident,
        _text(item, "title", 80),
        _names(item.get("when", ()), FACT_NAME, "states.when"),
        _names(item.get("tools", ()), TOOL_NAME, "states.tools"),
        prompt,
    )


def _states(value: object, tools: tuple[ToolEntry, ...]) -> tuple[StateSpec, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _fail("states")
    states = tuple(_state(item) for item in value)
    if not states:
        return ()
    if len(states) > MAX_STATES or len({s.id for s in states}) != len(states):
        raise _fail("states")
    if states[0].when:
        raise _fail("states.when")
    for before, after in zip(states, states[1:], strict=False):
        if not set(before.when) < set(after.when):
            raise _fail("states.when")
    names = {t.name for t in tools}
    offered = {name for s in states for name in s.tools}
    if not offered <= names or offered != names:
        raise _fail("states.tools")
    return states


def _steps(item: Mapping[str, object]) -> int:
    value = item.get("max_steps", 20)
    if type(value) is not int or not 1 <= value <= MAX_STEPS_CEILING:
        raise _fail("max_steps")
    return value


def _ext(item: Mapping[str, object]) -> dict[str, object]:
    value = item.get("ext", {})
    if not isinstance(value, Mapping) or "batten.states" in value:
        raise _fail("ext")
    return dict(value)


def _agent(item: object) -> AgentDeclaration:
    if not isinstance(item, Mapping) or not set(item) <= AGENT_KEYS:
        raise _fail("agent")
    ident = item.get("id")
    if not isinstance(ident, str) or AGENT_ID.fullmatch(ident) is None:
        raise _fail("id")
    version = item.get("version")
    if not isinstance(version, str) or SEMVER.fullmatch(version) is None:
        raise _fail("version")
    raw_tools = item.get("tools")
    if not isinstance(raw_tools, Sequence) or isinstance(raw_tools, (str, bytes)):
        raise _fail("tools")
    tools = tuple(_tool(t) for t in raw_tools)
    if len({t.name for t in tools}) != len(tools):
        raise _fail("tools")
    approval = item.get("approval", "auto")
    if approval not in {"auto", "manual"}:
        raise _fail("approval")
    evals = item.get("evals")
    if evals is not None and (not isinstance(evals, str) or not evals):
        raise _fail("evals")
    return AgentDeclaration(
        ident,
        version,
        _text(item, "title", 80),
        _text(item, "instructions", 65_536),
        _text(item, "alias", 63),
        tools,
        _steps(item),
        str(approval),
        _names(item.get("roles", ()), AGENT_ID, "roles"),
        _states(item.get("states", ()), tools),
        evals,
        _ext(item),
    )


def parse_agents(settings: object) -> tuple[AgentDeclaration, ...]:
    """Validate the requirement settings object, `{"agents": [...]}`."""
    if not isinstance(settings, Mapping) or set(settings) != {"agents"}:
        raise _fail("settings")
    items = settings["agents"]
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise _fail("agents")
    found = tuple(_agent(item) for item in items)
    if len({a.id for a in found}) != len(found):
        raise _fail("agents")
    return found


def check_agents(
    agents: Sequence[AgentDeclaration],
    operations: Collection[Operation],
    aliases: Collection[str],
    facts: Collection[str] | None = None,
) -> None:
    """Admission: every tool is a declared operation, every alias is declared, and (when
    `facts` is given) every fact a state names is registered. A tool calls the operation's
    plain form; selection kinds are never used by a tool (CONTRACT-032). A person-only
    operation is never a tool (CONTRACT-037)."""
    by_id = {op.id: op for op in operations}
    for agent in agents:
        if agent.alias not in aliases:
            raise _fail("alias")
        for entry in agent.tools:
            if entry.operation not in by_id:
                raise _fail("operation")
            if by_id[entry.operation].person_only:
                raise _fail("person_only")
        if facts is not None and not agent.facts <= set(facts):
            raise AgentError("unknown_fact", agent.id)


def check_aliases(settings: object, aliases: Collection[str]) -> None:
    """Host admission: declared agents parse and name declared model aliases. The binding
    checks the rest, with the operations and facts (`check_agents`)."""
    if settings is None:
        return
    if not {a.alias for a in parse_agents(settings)} <= set(aliases):
        raise _fail("alias")
