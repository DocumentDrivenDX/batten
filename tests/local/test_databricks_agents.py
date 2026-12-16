"""Agents on the Databricks host, on local PostgreSQL 18 with a fabricated endpoint."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from _databricks_place import Person, Place, cohort, http, place
from _stream import eventually, free_port, serving
from batten.contracts import Actor as HostActor
from batten.hosting.databricks import _serving
from batten.hosting.databricks._agents import _Recovering
from batten.hosting.databricks._credentials import ForwardedCredentials
from starlette.requests import Request

pytestmark = pytest.mark.integration


async def test_turns_call_the_model_and_the_tool_as_the_person_who_started_them(
    place: Place, http: httpx.AsyncClient
) -> None:
    """Two people on two instances. The model answers only after both requests that started
    the turns have ended, and each person follows on the instance that does not run the turn."""
    place.endpoint.gate.clear()
    ana, ben = Person(http, "ana"), Person(http, "ben")
    async with place.instance() as one, place.instance() as two:
        report = await ana.json("GET", f"{one}/credentials")
        assert set(report["purposes"]) == {"model"}
        (hers, first), (theirs, second) = await asyncio.gather(
            ana.start(one), ben.start(two)
        )
        await eventually(lambda: len(place.endpoint.bodies) == 2)
        near = asyncio.create_task(ana.follow(one, hers, "turn_ended"))
        far = asyncio.create_task(ana.follow(two, hers, "turn_ended"))
        await eventually(lambda: len(ana.following) == 2)
        place.endpoint.gate.set()
        streamed, replayed = await asyncio.gather(near, far)
        assert (
            "reply_text" in streamed
        )  # only the instance that runs the turn has the text
        assert "entries_appended" in replayed
        ended = await ana.result(two, hers, first)
        assert ended["stop_reason"] == "final"
        assert ended["messages"][-1]["content"] == "Noted it."
        assert (await ben.result(one, theirs, second))["stop_reason"] == "final"
        other = await http.get(f"{one}/agent/sessions/{hers}", headers=ben.headers)
        assert other.status_code == 404
    assert sorted(map(str, place.endpoint.authorization)) == (
        ["Bearer tok-ana"] * 2 + ["Bearer tok-ben"] * 2
    )
    assert place.endpoint.urls == {
        "https://workspace.example.org/serving-endpoints/chat/completions"
    }
    assert {b["model"] for b in place.endpoint.bodies} == {"chat-small"}
    assert dict(
        zip((c.actor.subject for c in place.worker.calls), place.worker.held)
    ) == {"user:ana@example.org": "tok-ana", "user:ben@example.org": "tok-ben"}
    assert _spent(place) == 4 * 15


def _spent(place: Place) -> int:
    with psycopg.connect(place.server.conninfo("postgres", place.database)) as db:
        row = db.execute("SELECT sum(tokens) FROM batten_store.model_spend").fetchone()
    assert row is not None
    return int(row[0])


async def test_without_the_persons_token_no_model_is_called(
    place: Place, http: httpx.AsyncClient
) -> None:
    ana = Person(http, "ana", token=False)
    async with place.instance() as one:
        session, turn = await ana.start(one)
        assert (await ana.result(one, session, turn))["stop_reason"] != "final"
    assert place.endpoint.bodies == [] and place.worker.calls == []


async def test_a_turn_keeps_the_token_no_longer_than_the_ceiling(
    place: Place, http: httpx.AsyncClient
) -> None:
    """The first model call is sent in time; the ceiling passes before the tool runs."""
    place.endpoint.gate.clear()
    ana = Person(http, "ana")
    limit = _serving.Limits(token_seconds=1.5)
    async with place.instance(limits=limit) as one:
        session, turn = await ana.start(one)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        await asyncio.sleep(1.6)
        place.endpoint.gate.set()
        assert (await ana.result(one, session, turn))["stop_reason"] != "final"
    assert place.endpoint.authorization == ["Bearer tok-ana"]
    assert place.worker.held == [None]


async def test_a_sibling_of_the_turn_loses_the_token_with_the_request(
    place: Place, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host's own route starts a task beside the turn. The turn is still waiting for the
    model, and so still has the token, when that task looks."""
    place.endpoint.gate.clear()
    look = asyncio.Event()
    siblings: list[asyncio.Task[str | None]] = []
    real = _Recovering.actor_for

    async def beside(person: HostActor) -> str | None:
        await look.wait()
        return await ForwardedCredentials().credential(person)

    async def actor_for(self: _Recovering, request: Request) -> Any:
        siblings.append(asyncio.create_task(beside(request.state.actor)))
        return await real(self, request)

    monkeypatch.setattr(_Recovering, "actor_for", actor_for)
    ana = Person(http, "ana")
    async with place.instance() as one:
        session, turn = await ana.start(one)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        look.set()
        assert set(await asyncio.gather(*siblings)) == {None} and len(siblings) == 2
        place.endpoint.gate.set()
        assert (await ana.result(one, session, turn))["stop_reason"] == "final"
    assert set(place.endpoint.authorization) == {"Bearer tok-ana"}
    assert place.worker.held == ["tok-ana"]
    # Each of the two model calls names a span of its own.
    assert len(place.endpoint.traces) == 2 and None not in place.endpoint.traces


async def test_the_standalone_host_serves_the_same_api(
    place: Place, http: httpx.AsyncClient
) -> None:
    app = place.standalone(place.path / "audit")
    port, ana = free_port(), Person(http, "ana")
    async with serving(app, port):
        api = f"http://127.0.0.1:{port}/api"
        session, turn = await ana.start(api)
        assert (await ana.result(api, session, turn))["stop_reason"] == "final"
        elsewhere = {**ana.headers, "origin": "https://evil.test"}
        refused = await http.post(f"{api}/agent/sessions", json={}, headers=elsewhere)
        assert refused.status_code == 403
        assert (await http.get(f"{api}/agent/sessions")).status_code == 403


async def test_a_drain_cancels_the_turn_and_ends_its_stream(
    place: Place, http: httpx.AsyncClient
) -> None:
    """The session goes on from another instance."""
    place.endpoint.gate.clear()
    ana = Person(http, "ana")
    async with place.instance() as one:
        session, turn = await ana.start(one)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        stream = asyncio.create_task(ana.follow(one, session, "never"))
        await eventually(lambda: len(ana.following) == 1)
        await place.hosts[-1].drain()
        await stream
    place.endpoint.gate.set()
    async with place.instance() as two:
        assert (await ana.result(two, session, turn))["stop_reason"] == "cancelled"
        url = f"{two}/agent/sessions/{session}/turns"
        again = await ana.json("POST", url, {"text": "Again", "request_id": "r2"})
        ended = await ana.result(two, session, again["turn_id"])
        assert ended["stop_reason"] == "final"


__all__ = ["cohort", "http", "place"]
