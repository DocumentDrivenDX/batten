"""Agents on a Databricks host where a workspace group admits people (SD-022 slice 3), on local
PostgreSQL 18 with a fake workspace, a fabricated endpoint and a clock the test moves.

Ana is on no roster: the group `GROUP` admits her. Ben is on the roster. Each read of the
workspace is worth `WINDOW` seconds of the host's clock; the event route's heartbeat follows
the loop's clock, which the test moves by hand. Nothing here ran against a workspace."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from _databricks_place import (
    PEOPLE,
    SETTINGS,
    Person,
    Place,
    Worker,
    cohort,
    headers,
)
from _loop_clock import LoopClock
from _stream import eventually
from batten.hosting.databricks import _serving, embedded
from batten.hosting.databricks.identity import DatabricksIdentities, Verified
from pgsupport import PgServer, q
from test_databricks_groups import GROUP

pytestmark = pytest.mark.integration
WINDOW = 60.0
HEARTBEAT = 15
OTHER = "888"
ADMITTING: dict[str, object] = {
    **SETTINGS,
    "stores": {
        **SETTINGS["stores"],  # ty: ignore[invalid-argument-type]
        "components": ["audit", "permissions", "model", "identity"],
    },
}


class Admitting(Place):
    """Ben on the roster; Ana admitted while the workspace says she is in `GROUP`."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.now = 0.0
        self.answers: dict[str, Verified] = {}
        self.join("ana", GROUP)
        self.join("ben")
        self.verifier = self.verify

    def join(self, name: str, *groups: str) -> None:
        self.answers[f"tok-{name}"] = (
            PEOPLE[name],
            f"{name}@example.org",
            frozenset(groups),
        )

    async def verify(self, token: str) -> Verified | None:
        return self.answers.get(token)

    def roster(self) -> dict[str, object]:
        ben = {"principal": "user:ben@example.org", "subject": "2@456", "key": "ben"}
        return {
            "identityBindings": [ben],
            "roles": [{"role": "member", "principals": [ben["principal"]]}],
            "groupRoles": [{"group": GROUP, "roles": ["member"], "admit": True}],
        }

    def rows(self, *operations: str) -> list[tuple[str, str, str]]:
        with psycopg.connect(self.server.conninfo("postgres", self.database)) as db:
            return db.execute(
                q(
                    "SELECT actor, operation, status FROM batten_store.audit_events"
                    " WHERE operation = ANY(%s) ORDER BY seq"
                ),
                (list(operations),),
            ).fetchall()

    def records(self, who: str, prefix: str) -> list[str]:
        """The statuses of `who`'s rows whose operation starts with `prefix`."""
        with psycopg.connect(self.server.conninfo("postgres", self.database)) as db:
            found = db.execute(
                q(
                    "SELECT status FROM batten_store.audit_events"
                    " WHERE actor = %s AND operation LIKE %s ORDER BY seq"
                ),
                (f"user:{who}@example.org", f"{prefix}%"),
            ).fetchall()
        return [row[0] for row in found]


@pytest.fixture
async def place(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> Admitting:
    found = Admitting(tmp_path, pg_server, new_database(True), ADMITTING)

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Worker, Path]]:
        yield found.worker, Path(mkdtemp(dir=tmp_path))

    monkeypatch.setattr(_serving, "stage", stage)
    monkeypatch.setattr(
        embedded,
        "DatabricksIdentities",
        partial(DatabricksIdentities, clock=lambda: found.now),
    )
    await found.prepare()
    return found


class Stream:
    """One person's open event stream, read in the background."""

    def __init__(self, response: httpx.Response) -> None:
        self.response, self.seen = response, ""
        self.task = asyncio.create_task(self._read())

    async def _read(self) -> None:
        async for text in self.response.aiter_text():
            self.seen += text

    @property
    def heartbeats(self) -> int:
        return self.seen.count(": heartbeat")

    @property
    def events(self) -> list[str]:
        return re.findall(r"^event: (\S+)$", self.seen, re.MULTILINE)


@asynccontextmanager
async def following(
    client: httpx.AsyncClient, api: str, who: str, session: str
) -> AsyncGenerator[Stream]:
    url = f"{api}/agent/events?session_id={session}&since=0"
    async with client.stream("GET", url, headers=headers(who)) as response:
        assert response.status_code == 200
        stream = Stream(response)
        try:
            yield stream
        finally:
            stream.task.cancel()
            await asyncio.gather(stream.task, return_exceptions=True)


async def beats(clock: LoopClock, streams: list[Stream], seconds: int) -> None:
    """Move the loop's clock a second at a time, letting the server and the client run."""
    for _ in range(seconds):
        await clock.advance(1)
        await asyncio.sleep(0.02)
        if any(s.task.done() for s in streams):
            return


ENDINGS = pytest.mark.parametrize("ending", ["left the group", "token gone"])


def end(place: Admitting, ending: str) -> str:
    """End Ana's admission one way or the other, and say the reason the record will hold."""
    if ending == "left the group":
        place.join("ana", OTHER)
        place.now += WINDOW
        return "no_admitting_group"
    place.now += _serving.Limits().token_seconds + WINDOW
    return "unverified"


@ENDINGS
async def test_a_quiet_stream_of_somebody_who_left_ends_at_its_heartbeat(
    place: Admitting, ending: str
) -> None:
    async with (
        place.instance() as api,
        httpx.AsyncClient(timeout=None) as client,
    ):
        ana, ben = Person(client, "ana"), Person(client, "ben")
        (hers, turn), (theirs, _) = await ana.start(api), await ben.start(api)
        assert (await ana.result(api, hers, turn))["stop_reason"] == "final"
        async with (
            following(client, api, "ana", hers) as mine,
            following(client, api, "ben", theirs) as other,
        ):
            await eventually(lambda: "turn_ended" in mine.seen)
            clock = LoopClock()
            for _ in range(
                2
            ):  # still in the group: the stream goes on past two windows
                place.now += WINDOW
                before = mine.heartbeats
                await beats(clock, [mine], HEARTBEAT + 1)
                await eventually(lambda: mine.heartbeats > before)
                assert not mine.task.done()
            reason = end(place, ending)
            await beats(clock, [mine], HEARTBEAT + 1)
            await asyncio.wait_for(mine.task, 5)
            before = other.heartbeats
            await beats(clock, [other], HEARTBEAT + 1)
            await eventually(lambda: other.heartbeats > before)
            assert not other.task.done()
        assert mine.events  # each event delivered has its one row, and only those
        delivered = [
            s for s in place.records("ana", "agent:authorization") if "event=" in s
        ]
        assert len(delivered) == len(mine.events)
        again = await client.get(f"{api}/agent/sessions/{hers}", headers=headers("ana"))
        if ending == "left the group":  # a new request brings a new token
            assert (again.status_code, again.json()) == (
                403,
                {"status": "denied", "code": "denied"},
            )
    reasons = [
        s for a, _, s in place.rows("identity:refused") if a.startswith("user:ana")
    ]
    assert reasons and set(reasons) == {reason}
    admitted = [a for a, _, _ in place.rows("identity:admitted")]
    assert set(admitted) == {"user:ana@example.org"} and len(admitted) >= 3


@ENDINGS
async def test_a_turn_of_somebody_who_left_ends_at_its_next_gate(
    place: Admitting, ending: str
) -> None:
    place.endpoint.gate.clear()
    async with (
        place.instance() as api,
        httpx.AsyncClient(timeout=20) as client,
    ):
        await Person(client, "ana").start(api)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        reason = end(place, ending)
        place.endpoint.gate.set()
        await eventually(
            lambda: any(
                s.startswith("turn_ended") for s in place.records("ana", "agent:turn")
            ),
            10,
        )
        assert len(place.endpoint.bodies) == 1 and place.worker.calls == []
    refused = place.records("ana", "agent:refusal")
    assert refused and all(s.startswith("person_not_admitted gate=") for s in refused)
    ended = [
        s for s in place.records("ana", "agent:turn") if s.startswith("turn_ended")
    ]
    assert ended[0].split()[1] == "reason=policy_denied"
    reasons = [
        s for a, _, s in place.rows("identity:refused") if a.startswith("user:ana")
    ]
    # Later gates, after the turn gave its token back, say unverified.
    assert reasons[0] == reason


async def test_a_turn_of_somebody_still_in_the_group_goes_past_two_windows(
    place: Admitting,
) -> None:
    place.endpoint.gate.clear()
    async with (
        place.instance() as api,
        httpx.AsyncClient(timeout=20) as client,
    ):
        ana = Person(client, "ana")
        session, turn = await ana.start(api)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        place.now += 2 * WINDOW
        place.endpoint.gate.set()
        ended = await ana.result(api, session, turn)
        assert ended["stop_reason"] == "final"
    assert [c.actor.subject for c in place.worker.calls] == ["user:ana@example.org"]
    assert place.worker.held == ["tok-ana"]
    assert place.records("ana", "agent:refusal") == []
    assert len(place.rows("identity:admitted")) >= 2


async def test_only_a_group_the_operator_marked_lets_somebody_use_the_agents(
    place: Admitting,
) -> None:
    place.join("ana", OTHER)
    async with (
        place.instance() as api,
        httpx.AsyncClient(timeout=20) as client,
    ):
        made = {"request_id": "c1", "spec": "helper"}
        refused = await client.post(
            f"{api}/agent/sessions", json=made, headers=headers("ana")
        )
        assert (refused.status_code, refused.json()) == (
            403,
            {"status": "denied", "code": "denied"},
        )
        place.join("ana", OTHER, GROUP)
        place.now += WINDOW
        joined = await client.post(
            f"{api}/agent/sessions", json=made, headers=headers("ana")
        )
        assert joined.status_code == 201, joined.text
    assert [s for _, _, s in place.rows("identity:refused")] == ["no_admitting_group"]
    assert place.endpoint.bodies == []


__all__ = ["cohort"]


async def test_a_request_whose_sender_left_while_it_arrived_gets_the_uniform_refusal(
    place: Admitting,
) -> None:
    """The gate admits the request; the person leaves before its body has arrived, so the agent
    API's own check refuses it. The answer is the gate's, and the reason is only recorded."""
    arrived = asyncio.Event()

    async def body() -> AsyncGenerator[bytes]:
        yield b'{"request_id": "c1", '
        await arrived.wait()
        yield b'"spec": "helper"}'

    async with (
        place.instance() as api,
        httpx.AsyncClient(timeout=20) as client,
    ):
        sent = asyncio.create_task(
            client.post(
                f"{api}/agent/sessions",
                content=body(),
                headers={**headers("ana"), "content-type": "application/json"},
            )
        )
        await eventually(lambda: bool(place.rows("identity:admitted")))
        end(place, "left the group")
        arrived.set()
        refused = await sent
        assert (refused.status_code, refused.json()) == (
            403,
            {"status": "denied", "code": "denied"},
        )
        assert refused.headers["cache-control"] == "no-store"
    assert [s for _, _, s in place.rows("identity:refused")] == ["no_admitting_group"]
    assert place.endpoint.bodies == []
