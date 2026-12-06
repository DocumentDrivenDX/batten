"""The local host's realtime route over a real socket. No PostgreSQL: the host is built and
served but never opened, and the route needs only identities and the broker."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx2 as httpx
import pytest
from _stream import eventually, free_port, serving
from approval_desk.cli import application
from batten.capabilities import RealtimeBindingConfig
from batten.hosting.local import (
    LocalRuntime,
    LocalSettings,
    read_audiences,
    write_audiences,
)
from batten.hosting.local._server import ReadyServer
from batten.realtime import Audience, Broker, RealtimeError, parse_channels

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
SETTINGS = {
    "realtime": {
        "channels": [
            {"id": "invoices", "payload": "invoice-event"},
            {"id": "inbox", "payload": "notice", "scope": "user"},
        ]
    }
}


def runtime(tmp_path: Path, **changes: object) -> LocalRuntime:
    assets = tmp_path / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "index.html").write_text("<h1>app</h1>")
    (assets / "thumbnail.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    base = replace(application(MODEL, assets), capability_settings=SETTINGS, **changes)
    (tmp_path / "data").mkdir(
        exist_ok=True
    )  # `initialize` makes this; the stream needs only the log
    settings = LocalSettings(tmp_path / "data", free_port(), 4, 60.0, 16384, 16, 600.0)
    return LocalRuntime(base, settings)


def stream(
    local: LocalRuntime, client: httpx.AsyncClient, channel: str, who: str | None
):
    cookies = {}
    if who is not None:
        cookies["batten_local"] = local.identities.login(who) or ""
    return client.stream(
        "GET",
        f"/apps/approval-desk/api/realtime/{channel}",
        cookies=cookies,
        timeout=10,
    )


def client_for(local: LocalRuntime) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=f"http://127.0.0.1:{local.settings.port}")


class Reader:
    """Reads one open stream in pieces; `until` waits for a marker, `rest` for the end."""

    def __init__(self, response: httpx.Response) -> None:
        self._chunks, self.seen = response.aiter_raw(), b""

    async def until(self, marker: bytes) -> bytes:
        while marker not in self.seen:
            self.seen += await anext(self._chunks, b"") or self._ended()
        return self.seen

    async def rest(self) -> bytes:
        async for chunk in self._chunks:
            self.seen += chunk
        return self.seen

    def _ended(self) -> bytes:
        raise AssertionError(f"stream ended: {self.seen!r}")


async def test_refusals_are_the_same_over_http(tmp_path: Path) -> None:
    local = runtime(tmp_path, realtime_audiences={"invoices": frozenset({"alex"})})
    async with (
        serving(local.asgi(), local.settings.port, "off"),
        client_for(local) as client,
    ):
        for channel, who, status in (
            ("invoices", None, 403),
            ("invoices", "blake", 403),  # a person, but not in the audience
            ("nope", "alex", 404),
        ):
            async with stream(local, client, channel, who) as response:
                assert response.status_code == status
                assert (await response.aread()) != b""
        assert local._broker is not None and local._broker.count() == 0
    frames_ = [
        json.loads(x) for x in (tmp_path / "data/audit.jsonl").read_text().splitlines()
    ]
    assert [(f["actor"], f["operation"], f["status"]) for f in frames_] == [
        ("blake", "realtime:subscribe:invoices", "permission_denied"),
        ("alex", "realtime:subscribe:nope", "unknown_channel"),
    ]


async def test_a_signed_in_person_receives_published_messages(tmp_path: Path) -> None:
    local = runtime(tmp_path)  # no audiences given: everyone, as initialize writes
    assert local._broker is not None
    broker = local._broker
    async with (
        serving(local.asgi(), local.settings.port, "off"),
        client_for(local) as client,
    ):
        async with stream(local, client, "invoices", "alex") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["cache-control"] == "no-store"
            reader = Reader(response)
            await reader.until(b": open\n\n")
            assert broker.publish(broker.spec("invoices"), {"id": "inv-1"}, None) == 1
            got = await reader.until(b"inv-1")
            body = json.loads(got.split(b"data: ", 1)[1].split(b"\n\n")[0])
            assert b"event: message" in got
            assert body["channel"] == "invoices" and body["value"] == {"id": "inv-1"}
            assert "at" in body
        await eventually(lambda: broker.count() == 0)  # the client disconnected


async def test_a_user_channel_reaches_only_the_person_it_is_for(tmp_path: Path) -> None:
    local = runtime(tmp_path)
    assert local._broker is not None
    broker = local._broker
    async with (
        serving(local.asgi(), local.settings.port, "off"),
        client_for(local) as client,
    ):
        async with (
            stream(local, client, "inbox", "alex") as alex,
            stream(local, client, "inbox", "blake") as blake,
        ):
            one, two = Reader(alex), Reader(blake)
            await one.until(b": open\n\n")
            await two.until(b": open\n\n")
            assert broker.publish(broker.spec("inbox"), {"t": 1}, "alex") == 1
            assert b'"t": 1' in await one.until(b'"t": 1')
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(two.until(b'"t": 1'), 0.3)


class Revocable:
    def __init__(self) -> None:
        self.revoked = False

    async def allowed(self, subject: str, channel: str) -> bool:
        return not self.revoked


async def test_keepalive_revocation_and_shutdown_end_a_stream(tmp_path: Path) -> None:
    access = Revocable()
    broker = Broker(access)  # a broker the host is given still works
    local = runtime(
        tmp_path, realtime=RealtimeBindingConfig(broker), realtime_keepalive=0.1
    )
    assert local._broker is broker
    async with (
        serving(local.asgi(), local.settings.port, "off"),
        client_for(local) as client,
    ):
        async with stream(local, client, "invoices", "alex") as response:
            reader = Reader(response)
            await reader.until(b": keepalive\n\n")
            access.revoked = True
            await asyncio.wait_for(reader.rest(), 3)  # ends within one keepalive
        await eventually(lambda: broker.count() == 0)
        access.revoked = False
        async with stream(local, client, "invoices", "alex") as response:
            reader = Reader(response)
            await reader.until(b": open\n\n")
            await asyncio.wait_for(broker.aclose(), 2)
            assert b": closed\n\n" in await asyncio.wait_for(reader.rest(), 3)


def test_the_audiences_file_round_trips_and_refuses_junk(tmp_path: Path) -> None:
    path = tmp_path / "audiences.json"
    given: dict[str, Audience] = {
        "invoices": "everyone",
        "ops": frozenset({"blake", "alex"}),
    }
    write_audiences(path, given)
    assert json.loads(path.read_text())["audiences"]["ops"] == ["alex", "blake"]
    assert read_audiences(path) == given
    for bad in (
        '{"audiences": []}',
        '{"audiences": {}, "x": 1}',
        '{"audiences": {"a": 3}}',
    ):
        path.write_text(bad)
        with pytest.raises(ValueError, match="audience"):
            read_audiences(path)
    channels = parse_channels(SETTINGS["realtime"]["channels"])
    assert [c.id for c in channels] == ["invoices", "inbox"]


def test_a_host_reads_the_audiences_file_in_its_data_directory(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()  # runtime() would also create it
    write_audiences(
        tmp_path / "data/realtime-audiences.json", {"invoices": frozenset()}
    )
    local = runtime(tmp_path)
    assert local._audiences == {"invoices": frozenset()}


async def test_declared_application_channel_without_audience_refuses_the_host(
    tmp_path: Path,
) -> None:
    with pytest.raises(RealtimeError, match="capability_unavailable"):
        runtime(tmp_path, realtime_audiences={"inbox": "everyone"})
    with pytest.raises(RealtimeError, match="capability_unavailable"):
        runtime(
            tmp_path, realtime_audiences={"invoices": "everyone", "typo": "everyone"}
        )


async def test_the_local_server_ends_streams_before_it_waits_for_connections(
    tmp_path: Path,
) -> None:
    local = runtime(tmp_path)
    assert local._broker is not None
    drain = local._broker.aclose
    async with (
        serving(
            local.asgi(),
            local.settings.port,
            "off",
            lambda config: ReadyServer(config, drain),
        ) as server,
        client_for(local) as client,
    ):
        async with stream(local, client, "invoices", "alex") as response:
            reader = Reader(response)
            await reader.until(b": open\n\n")
            server.should_exit = True  # as SIGTERM does; uvicorn would wait for us
            assert b": closed\n\n" in await asyncio.wait_for(reader.rest(), 5)
