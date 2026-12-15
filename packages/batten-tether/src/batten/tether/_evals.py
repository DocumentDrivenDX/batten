"""The agent evaluation runner (ADR-022 open question 1, SD-010 slice 5).

A thin batten runner over Tether: each case is one turn in a new session of a running
`AgentRuntime`, its model a replayed, fabricated Tether cassette (`tether.client.testing.
replay_model`). A case that needs a live model is listed and skipped. The runner checks what
the turn did (stop reason, tools offered, called and refused, reply text), never how a model
words it.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from batten.contracts import Actor as HostActor

from tether.client import (
    ClientProtocol,
    ModelPort,
    ModelRequest,
    StreamItem,
    TurnResult,
)

from ._runtime import AgentRuntime
from ._session import checked
from ._tools import REFUSALS

CASE_KEYS = frozenset({"id", "agent", "prompt", "held", "setup", "model", "expect"})
EXPECT_KEYS = frozenset({
    "stop_reason",
    "offered",
    "called",
    "not_called",
    "refused",
    "reply_contains",
    "reply_not_contains",
})
NOT_RUN = frozenset({"denied", "invalid_arguments"})
"""Tether's journal statuses for a call that was refused before the tool ran."""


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
    refused: Mapping[str, str] = field(default_factory=dict)  # tool: code
    reply_not_contains: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvalCase:
    id: str
    prompt: str
    expect: Expect
    agent: str | None = None
    setup: str | None = None
    model: Literal["replay", "live"] = "replay"
    held: Mapping[str, tuple[str, ...]] | None = None  # ids by kind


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
    refused = value.get("refused", {})
    if not isinstance(refused, dict) or not all(
        isinstance(code, str) for code in refused.values()
    ):
        raise EvalError(where + ".refused")
    return Expect(
        stop,
        None if offered is None else _names(offered, where + ".offered"),
        _names(value.get("called", []), where + ".called"),
        _names(value.get("not_called", []), where + ".not_called"),
        reply,
        refused,
        _names(value.get("reply_not_contains", []), where + ".reply_not_contains"),
    )


def _held(value: object, where: str) -> Mapping[str, tuple[str, ...]]:
    if not isinstance(value, dict):
        raise EvalError(where)
    try:
        return checked({kind: _names(ids, where) for kind, ids in value.items()})
    except ValueError:
        raise EvalError(where) from None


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
        _held(item["held"], where + ".held") if "held" in item else None,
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


async def _answers(
    client: ClientProtocol, session_id: str, result: TurnResult
) -> list[tuple[str, str | None]]:
    """Each answered call of the session's only turn, in order: its tool, and the refusal code
    the model was given, or None when the tool ran. Only Tether's journal says whether a tool
    that returned an error had run."""
    not_run: set[tuple[object, object]] = set()
    start: int | None = 0
    while start is not None:
        # A small page, so that the binding's own page limit allows it.
        page = await client.entries(session_id, start=start, limit=10)
        not_run |= {
            (e.facts.get("tool"), e.facts.get("reason"))
            for e in page.items
            if e.kind == "tool_call" and e.facts.get("status") in NOT_RUN
        }
        start = page.next_start
    names: dict[str | None, str] = {}
    answers: list[tuple[str, str | None]] = []
    for message in result.messages:
        names.update({c.id: c.name for c in message.tool_calls})
        if message.role == "tool":
            name, text = names[message.tool_call_id], message.content
            refused = (
                (name, text) in not_run
                if message.is_error
                else text.partition(": ")[0] in REFUSALS  # `result_text`
            )
            answers.append((name, text if refused else None))
    return answers


def check(
    case: EvalCase,
    result: TurnResult,
    first: ModelRequest | None,
    answers: Sequence[tuple[str, str | None]] = (),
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
    for tool, code in expect.refused.items():
        # Every call of the tool, so one that ran is never hidden by one that was refused.
        codes = [given for name, given in answers if name == tool]
        if not codes or codes != [code] * called.count(tool):
            failures.append(f"{tool} was not refused {code}")
    replies = [
        m.content for m in result.messages if m.role == "assistant" and m.content
    ]
    if expect.reply_contains is not None and not any(
        expect.reply_contains in r for r in replies
    ):
        failures.append("reply does not contain the expected text")
    if any(text in r for text in expect.reply_not_contains for r in replies):
        failures.append("reply contains a forbidden text")
    return tuple(failures)


def _prepare(
    fixture: Callable[..., Awaitable[None]], session_id: str
) -> Awaitable[None]:
    """Call the fixture, with the session id as its required parameter if it has one."""
    for p in inspect.signature(fixture).parameters.values():
        if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            if p.kind is p.KEYWORD_ONLY:
                return fixture(**{p.name: session_id})
            return fixture(session_id)
    return fixture()


async def run_cases(
    runtime: AgentRuntime,
    port: RecordingPort,
    cases: Sequence[EvalCase],
    *,
    actor: HostActor,
    roles: frozenset[str] = frozenset(),
    setup: Mapping[str, Callable[..., Awaitable[None]]] | None = None,
) -> tuple[EvalResult, ...]:
    """Run each replay case in order (the cassette replays in the same order) and skip the
    live ones. `setup` names the application's fixtures a case may ask for before its prompt is
    sent: a fixture with a required parameter is given the id of the case's session, and one
    without is called with nothing. A case that names `held` resources has its session started
    by `AgentRuntime.start_session`, before its fixture runs."""
    results: list[EvalResult] = []
    fixtures = dict(setup or {})
    client = runtime.client(actor, roles=roles)
    for case in cases:
        if case.model == "live":
            results.append(EvalResult(case.id, "skipped", ("needs a live model",)))
            continue
        if case.setup is not None and case.setup not in fixtures:
            raise EvalError(f"setup {case.setup}")
        agent = case.agent or runtime.agents[0].id
        if case.held is None:
            session_id = (await client.create(spec=agent)).id
        else:
            session_id = await runtime.start_session(actor, agent, case.held)
        if case.setup is not None:
            await _prepare(fixtures[case.setup], session_id)
        mark = len(port.requests)
        result = await (await client.send(session_id, case.prompt)).result()
        first = port.requests[mark] if len(port.requests) > mark else None
        answers = (
            await _answers(client, session_id, result) if case.expect.refused else ()
        )
        failures = check(case, result, first, answers)
        results.append(
            EvalResult(case.id, "failed" if failures else "passed", failures)
        )
    return tuple(results)
