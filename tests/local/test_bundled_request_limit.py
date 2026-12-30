"""How large a call a bundled app takes (CONTRACT-015): the operator's request bound
and the store's input reserve, over the HTTP route `batten run`
serves."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import (
    MAX_REQUEST_BYTES,
    REQUEST_BYTES,
    request_bytes,
    run_bundled_app,
)
from batten.umf_postgres.local._snapshot import INPUT_RESERVE, inputs_fit
from batten.umf_postgres.local.app_engine import AppEnginePostgres
from batten.umf_postgres.local.hosted_engine import HostedEnginePostgres, Unbound
from test_bundle_capabilities import POLICY

KEY = "0123456789abcdef0123456789abcdef"
PORT = 8999
ORIGIN = f"http://127.0.0.1:{PORT}"


def release() -> dict[str, bytes]:
    actions = [{"id": name, "authorization": POLICY} for name in ("note", "save")]
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [{"extensions": {"umf.actions": {"actions": actions}}}],
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.postgres/1",
        "sourceSha256": hashlib.sha256(source).hexdigest(),
        "operations": ["note", "save"],
        "actors": [{"id": "alex", "name": "Alex", "roles": []}],
        "records": [],
    }).encode()
    members = {"prepared.json": prepared}
    manifest = json.dumps({
        "format": "batten.bundle/3",
        "application": {
            "id": "example.app",
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
        "prepared": {n: hashlib.sha256(d).hexdigest() for n, d in members.items()},
    }).encode()
    return {"manifest.json": manifest, "application.umf.json": source, **members}


class Store(AppEnginePostgres):
    seen: list[dict[str, object]]

    async def prepare(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def _execute_app(self, call: OperationCall, read: bool) -> OperationOutcome:
        self.seen.append(dict(call.inputs))
        return OperationOutcome("succeeded", call.key or "", {"status": "applied"})


Calls = Callable[[httpx.AsyncClient], Any]


async def serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    calls: Calls,
    max_request_bytes: int | None = None,
) -> list[dict[str, object]]:
    seen: list[dict[str, object]] = []

    def store(*given: Any) -> Store:
        built = Store(*given)
        built.seen = seen
        return built

    class Server:
        def __init__(self, config: Any) -> None:
            self.app = config.app

        async def serve(self) -> None:
            transport = httpx.ASGITransport(app=self.app, client=("127.0.0.1", 1))
            async with (
                self.app.router.lifespan_context(self.app),
                httpx.AsyncClient(transport=transport, base_url=ORIGIN) as http,
            ):
                login = await http.post(
                    "/api/local-session",
                    json={"actor": "alex"},
                    headers={"origin": ORIGIN},
                )
                assert login.status_code == 200
                await calls(http)

    (tmp_path / "data").mkdir()
    monkeypatch.setattr(_app_cli, "AppEnginePostgres", store)
    monkeypatch.setattr(_app_cli, "ReadyServer", Server)
    args = argparse.Namespace(
        data=tmp_path / "data",
        port=PORT,
        init=False,
        readmit=False,
        prepared=None,
        prepared_sha256=None,
        max_request_bytes=max_request_bytes,
        operation=None,
        actor=None,
    )
    assert await run_bundled_app(args, release(), lambda _: Unbound()) == 0
    return seen


def body(inputs: dict[str, str]) -> bytes:
    return json.dumps({"inputs": inputs, "key": KEY}, ensure_ascii=False).encode()


async def call(
    http: httpx.AsyncClient, operation: str, inputs: dict[str, str]
) -> httpx.Response:
    return await http.post(
        f"/api/operations/{operation}",
        content=body(inputs),
        headers={"origin": ORIGIN, "content-type": "application/json"},
    )


def edits(count: int, text: str = "fabricated screen title") -> str:
    return json.dumps(
        [
            {"op": "set", "path": f"/screens/{n}/title", "value": text}
            for n in range(count)
        ],
        ensure_ascii=False,
    )


async def test_a_request_over_16_kib_is_refused_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statuses: list[int] = []

    async def calls(http: httpx.AsyncClient) -> None:
        statuses.append((await call(http, "note", {"text": "x" * 20_000})).status_code)
        statuses.append((await call(http, "note", {"text": "x" * 8_000})).status_code)

    seen = await serve(tmp_path, monkeypatch, calls)
    assert statuses == [400, 200]
    assert [len(str(s["text"])) for s in seen] == [8_000]


async def test_the_operator_may_raise_the_request_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies: list[httpx.Response] = []

    async def calls(http: httpx.AsyncClient) -> None:
        replies.append(await call(http, "note", {"text": "x" * 40_000}))
        replies.append(await call(http, "note", {"text": "x" * 300_000}))

    seen = await serve(tmp_path, monkeypatch, calls, max_request_bytes=262_144)
    assert replies[0].status_code == 200
    assert replies[1].status_code == 400
    assert [len(str(s["text"])) for s in seen] == [40_000]


async def test_a_large_call_is_refused_before_the_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies: list[httpx.Response] = []

    async def calls(http: httpx.AsyncClient) -> None:
        replies.append(await call(http, "note", {"edits": edits(2_000)}))

    seen = await serve(tmp_path, monkeypatch, calls, max_request_bytes=262_144)
    assert replies[0].status_code == 400
    assert replies[0].json()["status"] == "invalid"
    assert replies[0].json()["code"] == "inputs_too_large"
    assert seen == []


def test_the_request_bound_is_the_operators_within_a_range() -> None:
    assert request_bytes(None) == REQUEST_BYTES == 16_384
    assert request_bytes(MAX_REQUEST_BYTES) == 1_048_576
    for given in (REQUEST_BYTES - 1, MAX_REQUEST_BYTES + 1, 0, -1):
        with pytest.raises(ValueError, match="--max-request-bytes"):
            request_bytes(given)


def test_the_store_takes_inputs_up_to_its_reserve() -> None:
    envelope = len(json.dumps({"operation": "note", "inputs": {"text": ""}}))
    room = INPUT_RESERVE - envelope
    assert inputs_fit("note", {"text": "x" * room})
    assert not inputs_fit("note", {"text": "x" * (room + 1)})
    assert not inputs_fit("note", {"text": "é" * (room // 6 + 1)})


def test_a_hosted_store_keeps_no_input_reserve() -> None:
    assert AppEnginePostgres.bounds_inputs and not HostedEnginePostgres.bounds_inputs
