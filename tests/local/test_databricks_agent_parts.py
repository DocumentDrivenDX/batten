"""The parts of the Databricks agent host that need no database."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import httpx2 as httpx
import pytest
from agent_support import binding, limits
from batten.agent import AgentError
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor
from batten.hosting.databricks._agent_operator import AgentOperator
from batten.hosting.databricks._agents import check_agents
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._credentials import (
    _HELD,
    ForwardedCredentials,
    TokenVault,
)
from batten.hosting.databricks._model_serving import serving_alias
from batten.model import (
    AliasBinding,
    AliasSpec,
    Budget,
    Reply,
    Request,
    Spend,
    create_models,
)
from batten.tether._api import RECOVERY_SECONDS, _Recovering
from batten.tether._turns import lending

ANA = Actor("user:ana@example.org", "1")
AGENT = {
    "id": "helper",
    "version": "0.1.0",
    "title": "Helper",
    "instructions": "Help.",
    "alias": "assistant",
    "tools": [],
    "max_steps": 2,
}


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_a_turn_keeps_its_own_hold_and_its_siblings_lose_the_token() -> None:
    """The turn, a task the request started before it and one after it, all still running when
    the request has ended."""
    vault, ended = TokenVault(), asyncio.Event()

    async def later() -> list[str | None]:
        await ended.wait()
        return [vault.token_for(ANA), vault.token_for(Actor("user:ben", "2"))]

    with vault.hold(ANA, "tok-ana"):
        before = asyncio.create_task(later())
        with vault.lend() as give_back:
            turn = asyncio.create_task(later())
            last = asyncio.create_task(later())
        after = asyncio.create_task(later())
        assert vault.token_for(ANA) == "tok-ana"
    assert vault.token_for(ANA) is None  # the request's own context holds nothing now
    ended.set()
    assert await turn == ["tok-ana", None]
    assert await before == await after == [None, None]
    give_back()
    give_back()
    assert await last == ["tok-ana", None]


async def test_a_turn_that_ended_has_no_token_while_the_request_still_runs() -> None:
    vault, ended = TokenVault(), asyncio.Event()

    async def later() -> str | None:
        await ended.wait()
        return vault.token_for(ANA)

    with vault.hold(ANA, "tok-ana"):
        with vault.lend() as first:
            one = asyncio.create_task(later())
        with vault.lend():
            two = asyncio.create_task(later())
        first()
        ended.set()
        assert (await one, await two) == (None, "tok-ana")
        assert vault.token_for(ANA) == "tok-ana"


async def test_a_turn_that_did_not_start_keeps_nothing() -> None:
    vault, held = TokenVault(), []
    with vault.hold(ANA, "tok-ana"):
        with pytest.raises(OSError), vault.lend():
            held.append(_HELD.get())
            raise OSError("fabricated")
        assert vault.token_for(ANA) == "tok-ana"
    assert held[0] is not None and held[0].token is None


async def test_a_loan_ends_at_the_requests_own_ceiling() -> None:
    clock = Clock()
    vault = TokenVault(60, clock)
    with vault.hold(ANA, "tok-ana"):
        clock.now = 30
        with vault.lend():
            read = asyncio.create_task(ForwardedCredentials(vault).credential(ANA))
        clock.now = 60
    assert await read is None
    emptied = TokenVault(0.01)
    with emptied.hold(ANA, "tok-ana"), emptied.lend():
        held = _HELD.get()
    assert held is not None and held.token == "tok-ana"
    await asyncio.sleep(0.05)
    assert held.token is None  # not only refused: gone


async def test_nothing_is_lent_without_a_token() -> None:
    vault = TokenVault()
    with vault.lend() as give_back:
        give_back()
    with vault.hold(ANA, None), vault.lend() as give_back:
        give_back()
    with vault.hold(ANA, "tok-ana") as end:
        end()  # the response has been sent
        with vault.lend():
            assert vault.token_for(ANA) is None


class Turns:
    """A Tether client whose turns end when the test says."""

    def __init__(self) -> None:
        self.end: asyncio.Future[object] = asyncio.get_running_loop().create_future()
        self.refuse = False

    async def send(self, _session: str, _text: str, **_given: object) -> object:
        if self.refuse:
            raise ValueError("refused")
        return SimpleNamespace(result=lambda: self.end)

    resume = send

    async def confirm(self, *_: object) -> None:
        return None

    async def get(self, session: str) -> str:
        return session


async def test_a_turn_borrows_once_and_gives_back_when_it_ends_or_never_starts() -> (
    None
):
    log: list[str] = []

    @contextmanager
    def lend() -> Generator[Callable[[], None]]:
        log.append("lent")
        yield lambda: log.append("back")

    turns = Turns()
    client = lending(cast(Any, lambda _actor: turns), lend)(cast(Any, None))
    assert await client.get("s") == cast(Any, "s")
    assert log == []
    await client.send("s", "hello", request_id="r")
    await asyncio.sleep(0)
    assert log == ["lent"]
    turns.end.set_exception(RuntimeError("the turn failed"))
    await asyncio.sleep(0.01)
    assert log == ["lent", "back"]
    assert await client.confirm("s", "i", cast(Any, None)) is None
    turns.refuse = True
    with pytest.raises(ValueError):
        await client.send("s", "hello")
    assert log == ["lent", "back"] * 3


def release(schema: str | None = "batten_agent", **agent: object) -> Any:
    return SimpleNamespace(
        settings={"agents": {"agents": [{**AGENT, **agent}]}},
        stores=SimpleNamespace(agent_schema=schema),
        operations=(),
    )


class Echo:
    async def complete(self, request: Request) -> Reply:
        return Reply("ok", 1, 1)


def alias(identity: Any = "caller", **more: Any) -> AliasBinding:
    return serving_alias(
        "chat-small",
        Budget(1000),
        limits()[1],
        workspace="workspace.example.org",
        identity=identity,
        **more,
    )


def test_a_host_refuses_agents_it_could_not_run() -> None:
    operator = AgentOperator(binding())
    model = ModelBindingConfig({"assistant": alias()})
    given = DatabricksBindings(model=model, agents=operator)
    check_agents(release(), given)
    check_agents(cast(Any, SimpleNamespace(settings={})), None)
    as_app = ModelBindingConfig({"assistant": alias("application")})
    plain = ModelBindingConfig({"assistant": AliasBinding("m", Echo(), Budget(10))})
    stored = replace(operator.binding, storage=cast(Any, object()))
    for deployment, bindings, message in (
        (release(), None, "must bind them"),
        (release(), replace(given, agents=None), "must bind them"),
        (release(None), given, "need an agent schema"),
        (release(), replace(given, model=None), "needs a model alias"),
        (release(), replace(given, model=plain), "needs a model alias"),
        (release(), replace(given, model=as_app), "identity 'caller'"),
        (release(alias="other"), given, "needs a model alias"),
        (release(), replace(given, agents=AgentOperator(stored)), "agent schema"),
    ):
        with pytest.raises(ValueError, match=message):
            check_agents(deployment, bindings)
    with pytest.raises(AgentError):
        check_agents(release(max_steps=0), given)


async def test_turns_left_by_a_dead_instance_are_looked_for_now_and_then() -> None:
    clock, asked = Clock(), []

    class Inner:
        async def actor_for(self, request: object) -> object:
            return SimpleNamespace(id=request)

    class Store:
        async def recover_owner(self, actor: Any) -> None:
            asked.append(actor.id)
            raise RuntimeError("the database is away")

    found = _Recovering(cast(Any, Inner()), cast(Any, Store()), clock)
    for who in ("ana", "ana", "ben"):
        assert (await found.actor_for(cast(Any, who))).id == who
    clock.now = RECOVERY_SECONDS
    await found.actor_for(cast(Any, "ana"))
    assert asked == ["ana", "ben", "ana"]


async def test_complete_calls_the_endpoint_as_the_application() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        frame = {
            "id": "r1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "chat-small",
            "choices": [
                {"index": 0, "delta": {"content": "Hi."}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode(),
        )

    async def application() -> str:
        return "Bearer app-token"

    bound = alias(
        "application",
        authorization=application,
        transport=httpx.MockTransport(answer),
    )
    models = create_models(
        [AliasSpec("assistant", max_output_tokens=16)],
        {"assistant": bound},
        Spend(),
        ANA,
    )
    reply = await models.alias("assistant").complete([
        {"role": "user", "content": "Hello"}
    ])
    assert reply.text == "Hi."
    assert [r.headers["authorization"] for r in seen] == ["Bearer app-token"]


def test_an_endpoint_names_one_workspace_host_and_one_endpoint() -> None:
    for workspace in (
        "https://w.example.org",
        "w.example.org/x",
        "localhost",
        "W.e.org",
    ):
        with pytest.raises(ValueError, match="bare host name"):
            serving_alias(
                "chat-small",
                Budget(1),
                limits()[1],
                workspace=workspace,
                identity="caller",
            )
    with pytest.raises(ValueError, match="endpoint name"):
        serving_alias(
            "../chat",
            Budget(1),
            limits()[1],
            workspace="w.example.org",
            identity="caller",
        )
