"""A person revoked while the local host runs loses what they already have open: an agent
session's stream, a turn that is running and a realtime channel. The host is built and served but never opened, so no
PostgreSQL. The loop's clock is moved by hand, so the real 15 s intervals need no wait."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from _loop_clock import LoopClock
from _stream import serving
from agent_support import Frames, agent_runtime, agent_settings
from batten.capabilities import RealtimeBindingConfig
from batten.contracts import Actor
from batten.hosting.local import LocalRuntime
from batten.realtime import Broker
from batten.tether import AgentRuntime, HostAuthenticator, mount_api
from starlette.requests import Request
from test_local_realtime import Reader, runtime
from test_session_scope import AGENT
from tether.client import (
    Change,
    ExecutionDenied,
    ModelPort,
    ModelRequest,
    ModelResponse,
    ProvidedStorage,
    SessionPatch,
    TextDelta,
)
from tether.client.testing import fabricated_storage
from tether.models.testing import ScriptedModel

RECHECK = 15
"""The default of `realtime_keepalive`, and of the event route's heartbeat."""
BASE = "/apps/approval-desk/api"


@asynccontextmanager
async def listening(
    local: LocalRuntime, path: str, who: str
) -> AsyncGenerator[tuple[Reader, str]]:
    """An open stream of `who`, and their session cookie."""
    cookie = local.identities.login(who)
    assert cookie is not None
    async with (
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{local.settings.port}", timeout=None
        ) as client,
        client.stream(
            "GET", f"{BASE}/{path}", cookies={"batten_local": cookie}
        ) as response,
    ):
        assert response.status_code == 200
        yield Reader(response), cookie


async def ends_within(
    seconds: int,
    reader: Reader,
    clock: LoopClock,
    each: Callable[[int], Awaitable[None]] | None = None,
) -> None:
    """The stream ends once the clock has moved this far, with `each` called after every
    second. The clock then stands still while the server writes its last audit row."""
    rest = asyncio.create_task(reader.rest())
    try:
        for second in range(1, seconds + 1):
            await clock.advance(1)
            if each is not None:
                await each(second)
            await asyncio.sleep(0.02)  # the server and the client take their turns
        await asyncio.wait({rest}, timeout=5)
        assert rest.done(), f"still open: {reader.seen[-300:]!r}"
    finally:
        rest.cancel()
        await asyncio.gather(rest, return_exceptions=True)


def after(reader: Reader) -> list[int]:
    """The seconds after the revocation whose events the person was still given."""
    return sorted({int(n) for n in re.findall(rb"after-(\d+)", reader.seen)})


class Anyone:
    """The access of a broker the application supplies, which knows nobody's revocation."""

    async def allowed(self, subject: str, channel: str) -> bool:
        return True


@pytest.mark.parametrize("supplied", [False, True], ids=["built", "supplied"])
@pytest.mark.parametrize("busy", [True, False], ids=["busy", "quiet"])
async def test_a_revoked_person_loses_an_open_realtime_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, busy: bool, supplied: bool
) -> None:
    given = RealtimeBindingConfig(Broker(Anyone())) if supplied else None
    local, clock = runtime(tmp_path, realtime=given), LoopClock()
    monkeypatch.setattr("batten.realtime.sse.time", SimpleNamespace(monotonic=clock))
    broker = local._broker
    assert broker is not None
    spec = broker.spec("invoices")
    async with (
        serving(local.asgi(), local.settings.port, "off"),
        listening(local, "realtime/invoices", "alex") as (alex, _),
        listening(local, "realtime/invoices", "blake") as (blake, _),
    ):
        await alex.until(b": open\n\n")
        await blake.until(b": open\n\n")
        local.identities.revoke("alex")

        async def publish(second: int) -> None:
            if busy:
                broker.publish(spec, {"id": f"after-{second}"}, None)

        await ends_within(RECHECK + 1, alex, clock, publish)
        assert all(second < RECHECK for second in after(alex))
        broker.publish(spec, {"id": "later"}, None)
        await asyncio.wait_for(blake.until(b"later"), 3)  # nobody else's stream ends
    log = (tmp_path / "data/audit.jsonl").read_text()
    assert log.count('"revoked"') == 1


async def test_a_person_who_signs_out_loses_an_open_realtime_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, clock = runtime(tmp_path), LoopClock()
    monkeypatch.setattr("batten.realtime.sse.time", SimpleNamespace(monotonic=clock))
    async with (
        serving(local.asgi(), local.settings.port, "off"),
        listening(local, "realtime/invoices", "alex") as (alex, cookie),
    ):
        await alex.until(b": open\n\n")
        local.identities.logout(cookie)
        await ends_within(RECHECK + 1, alex, clock)


@asynccontextmanager
async def agents(
    local: LocalRuntime, model: ModelPort | None = None, frames: Frames | None = None
) -> AsyncGenerator[tuple[AgentRuntime, ProvidedStorage]]:
    """The agent API mounted on the local host, as an application mounts it."""

    def person(request: Request) -> Actor | None:
        return local.identities.resolve(request.cookies.get("batten_local"))

    async with (
        fabricated_storage() as storage,
        agent_runtime(
            local.host,
            frames or Frames(),
            model or ScriptedModel([]),
            agent_settings(),
            storage=storage,
            operations=local.application.operations,
        ) as running,
    ):
        origin = f"http://127.0.0.1:{local.settings.port}"
        local.mount(mount_api(running, HostAuthenticator(person), origin=origin))
        yield running, storage


async def rename(storage: ProvidedStorage, session: str, who: str, title: str) -> None:
    """A change in the session that asks no gate of its own."""
    await storage.store.update(session, who, SessionPatch(title=title))


async def started(local: LocalRuntime, running: AgentRuntime, who: str) -> str:
    actor = local.identities.resolve(local.identities.login(who))
    assert actor is not None
    return (await running.client(actor).create(spec=AGENT)).id


@pytest.mark.parametrize("busy", [True, False], ids=["busy", "quiet"])
async def test_a_revoked_person_loses_an_open_session_stream(
    tmp_path: Path, busy: bool
) -> None:
    local = runtime(tmp_path)
    async with agents(local) as (running, storage):
        one, two = [await started(local, running, who) for who in ("alex", "blake")]
        clock = LoopClock()
        async with (
            serving(local.asgi(), local.settings.port, "off"),
            listening(local, f"agent/events?session_id={one}&since=0", "alex") as (
                alex,
                _,
            ),
            listening(local, f"agent/events?session_id={two}&since=0", "blake") as (
                blake,
                _,
            ),
        ):
            await rename(storage, one, "alex", "before")
            await alex.until(b"before")
            local.identities.revoke("alex")

            async def change(second: int) -> None:
                if busy:
                    await rename(storage, one, "alex", f"after-{second}")

            await ends_within(1 if busy else RECHECK + 1, alex, clock, change)
            assert after(alex) == []
            await rename(storage, two, "blake", "later")
            await asyncio.wait_for(blake.until(b"later"), 3)


async def shown(stream: AsyncIterator[Change], title: str) -> None:
    async for item in stream:
        if any(e.facts.get("value") == title for e in getattr(item, "entries", ())):
            return


async def test_a_revoked_person_loses_a_stream_followed_in_process(
    tmp_path: Path,
) -> None:
    """`AgentRuntime.client(actor).follow`, which no request and no cookie stands behind."""
    local = runtime(tmp_path)
    async with agents(local) as (running, storage):
        session = await started(local, running, "alex")
        actor = local.identities.resolve(local.identities.login("alex"))
        assert actor is not None
        stream = running.client(actor).follow(session_id=session, since=0)
        await rename(storage, session, "alex", "before")
        await asyncio.wait_for(shown(stream, "before"), 3)
        local.identities.revoke("alex")
        await rename(storage, session, "alex", "after")
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await asyncio.wait_for(shown(stream, "after"), 3)


class Paused:
    """A model that answers in two parts and waits between them until `go` is set."""

    provider = "paused"

    def __init__(self) -> None:
        self.waiting, self.go = 0, asyncio.Event()

    async def stream(
        self, request: ModelRequest
    ) -> AsyncIterator[TextDelta | ModelResponse]:
        yield TextDelta(text="before ")
        self.waiting += 1
        await self.go.wait()
        yield TextDelta(text="after")
        yield ModelResponse(content="before after", finish_reason="stop")


@pytest.mark.parametrize("ending", ["revoked", "signed out"])
async def test_a_person_who_lost_access_loses_the_turn_that_is_running(
    tmp_path: Path, ending: str
) -> None:
    local, model, frames = runtime(tmp_path), Paused(), Frames()
    async with agents(local, model, frames) as (running, _):
        turns = {}
        for who in ("alex", "blake"):
            actor = local.identities.resolve(local.identities.login(who))
            assert actor is not None
            client = running.client(actor)
            session = (await client.create(spec=AGENT)).id
            turns[who] = actor, await client.send(session, "hello")
        async with asyncio.timeout(5):
            while model.waiting < 2:
                await asyncio.sleep(0.01)
        alex = turns["alex"][0]
        if ending == "revoked":
            local.identities.revoke("alex")
        else:
            local.identities.logout(alex.session)
        model.go.set()
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await asyncio.wait_for(turns["alex"][1].result(), 5)
        ended = await asyncio.wait_for(turns["blake"][1].result(), 5)
        assert ended.stop_reason == "final"  # nobody else's turn ends
    refused = frames.of("agent:refusal:unknown")
    assert {f[0] for f in refused} == {"alex"}
    assert all(f[3].startswith("person_not_admitted gate=") for f in refused)
    ends = {
        f[0]: f[3].split()[1]
        for f in frames.of(f"agent:turn:{AGENT}")
        if f[3].startswith("turn_ended")
    }
    assert ends["alex"] == "reason=policy_denied" != ends["blake"]
