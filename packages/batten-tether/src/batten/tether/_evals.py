"""The agent evaluation runner (ADR-022 open question 1, SD-010 slice 5).

A thin batten runner over Tether: each case is one turn in a new session of a running
`AgentRuntime`, its model a replayed, fabricated Tether cassette (`tether.client.testing.
replay_model`). A case that needs a live model is listed and skipped. The runner checks what
the turn did (stop reason, tools offered and called, reply text), never how a model words it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from batten.contracts import Actor as HostActor

from tether.client import ModelPort, ModelRequest, StreamItem, TurnResult

from ._runtime import AgentRuntime

CASE_KEYS = frozenset({"id", "agent", "prompt", "setup", "model", "expect"})
EXPECT_KEYS = frozenset({
    "stop_reason",
    "offered",
    "called",
    "not_called",
    "reply_contains",
})


class EvalError(Exception):
    """`invalid_case`; `detail` names the case line and key, never its text."""

    def __init__(self, detail: str) -> None:
        super().__init__("invalid_case")
        self.code, self.detail = "invalid_case", detail


@dataclass(frozen=True)
class Expect:
    stop_reason: str = "final"
    offered: tuple[str, ...] | None = None  # the tools of the turn's first model step
    called: tuple[str, ...] = ()  # in order
    not_called: tuple[str, ...] = ()
    reply_contains: str | None = None


@dataclass(frozen=True)
class EvalCase:
    id: str
    prompt: str
    expect: Expect
    agent: str | None = None
    setup: str | None = None
    model: Literal["replay", "live"] = "replay"


@dataclass(frozen=True)
class EvalResult:
    case: str
    outcome: Literal["passed", "failed", "skipped"]
    failures: tuple[str, ...] = field(default_factory=tuple)


def _names(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise EvalError(where)
    return tuple(value)


def _expect(value: object, where: str) -> Expect:
    if not isinstance(value, dict) or not set(value) <= EXPECT_KEYS:
        raise EvalError(where)
    offered = value.get("offered")
    stop, reply = value.get("stop_reason", "final"), value.get("reply_contains")
    if not isinstance(stop, str) or (reply is not None and not isinstance(reply, str)):
        raise EvalError(where)
    return Expect(
        stop,
        None if offered is None else _names(offered, where + ".offered"),
        _names(value.get("called", []), where + ".called"),
        _names(value.get("not_called", []), where + ".not_called"),
        reply,
    )


def _case(line: str, number: int) -> EvalCase:
    where = f"line {number}"
    try:
        item = json.loads(line)
    except ValueError:
        raise EvalError(where) from None
    if not isinstance(item, dict) or not set(item) <= CASE_KEYS:
        raise EvalError(where)
    ident, prompt, model = (
        item.get("id"),
        item.get("prompt"),
        item.get("model", "replay"),
    )
    agent, setup = item.get("agent"), item.get("setup")
    texts = (ident, prompt)
    optional = (agent, setup)
    if not all(isinstance(v, str) and v for v in texts) or model not in {
        "replay",
        "live",
    }:
        raise EvalError(where)
    if not all(v is None or isinstance(v, str) for v in optional):
        raise EvalError(where)
    return EvalCase(
        str(ident),
        str(prompt),
        _expect(item.get("expect", {}), where + ".expect"),
        agent,
        setup,
        model,
    )


def parse_cases(text: str) -> tuple[EvalCase, ...]:
    """JSON Lines, one case per non-blank line; ids are unique."""
    cases = tuple(
        _case(line, number)
        for number, line in enumerate(text.splitlines(), 1)
        if line.strip()
    )
    if len({c.id for c in cases}) != len(cases):
        raise EvalError("duplicate id")
    return cases


class RecordingPort:
    """Wraps the cassette port and keeps each request, so the runner sees what was offered."""

    def __init__(self, inner: ModelPort) -> None:
        self.inner, self.provider = inner, inner.provider
        self.requests: list[ModelRequest] = []

    def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        self.requests.append(request)
        return self.inner.stream(request)


def check(
    case: EvalCase, result: TurnResult, first: ModelRequest | None
) -> tuple[str, ...]:
    expect, failures = case.expect, []
    if result.stop_reason != expect.stop_reason:
        failures.append(f"stop_reason {result.stop_reason}")
    if expect.offered is not None:
        offered = set() if first is None else {t.name for t in first.tools}
        if offered != set(expect.offered):
            failures.append("offered " + ",".join(sorted(offered)))
    called = tuple(c.name for m in result.messages for c in m.tool_calls)
    if called != expect.called:
        failures.append("called " + ",".join(called))
    if set(called) & set(expect.not_called):
        failures.append("called a forbidden tool")
    replies = [
        m.content for m in result.messages if m.role == "assistant" and m.content
    ]
    if expect.reply_contains is not None and not any(
        expect.reply_contains in r for r in replies
    ):
        failures.append("reply does not contain the expected text")
    return tuple(failures)


async def run_cases(
    runtime: AgentRuntime,
    port: RecordingPort,
    cases: Sequence[EvalCase],
    *,
    actor: HostActor,
    roles: frozenset[str] = frozenset(),
    setup: Mapping[str, Callable[[], Awaitable[None]]] | None = None,
) -> tuple[EvalResult, ...]:
    """Run each replay case in order (the cassette replays in the same order) and skip the
    live ones. `setup` names the application's fixtures a case may ask for first."""
    results: list[EvalResult] = []
    fixtures = dict(setup or {})
    client = runtime.client(actor, roles=roles)
    for case in cases:
        if case.model == "live":
            results.append(EvalResult(case.id, "skipped", ("needs a live model",)))
            continue
        if case.setup is not None:
            if case.setup not in fixtures:
                raise EvalError(f"setup {case.setup}")
            await fixtures[case.setup]()
        mark = len(port.requests)
        session = await client.create(spec=case.agent or runtime.agents[0].id)
        result = await (await client.send(session.id, case.prompt)).result()
        first = port.requests[mark] if len(port.requests) > mark else None
        failures = check(case, result, first)
        results.append(
            EvalResult(case.id, "failed" if failures else "passed", failures)
        )
    return tuple(results)
