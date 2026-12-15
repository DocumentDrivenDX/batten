"""How large a call a bundled app takes (CONTRACT-015): the operator's request bound, the
hook's message bound and the worker's input reserve, over the HTTP route `batten run`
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
    hook_message_bytes,
    request_bytes,
    run_bundled_app,
)
from batten.umf_postgres.local._snapshot import INPUT_RESERVE, inputs_fit
from batten.umf_postgres.local.app_worker import AppWorkerPostgres
from test_bundle_hooks import FIXTURES, POLICY, UNGATED, needs_node

KEY = "0123456789abcdef0123456789abcdef"
PORT = 8999
ORIGIN = f"http://127.0.0.1:{PORT}"


def release() -> dict[str, bytes]:
    """A prepared release with `note`, a plain worker action, and `save`, which has a hook."""
    actions = [{"id": name, "authorization": POLICY} for name in ("note", "save")]
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [{"extensions": {"umf.actions": {"actions": actions}}}],
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": hashlib.sha256(source).hexdigest(),
        "operations": ["note", "save"],
        "actors": [{"id": "alex", "name": "Alex", "roles": []}],
        "records": [],
    }).encode()
    members = {
        "prepared.json": prepared,
        "worker.mjs": b"w",
        "hooks/save.mjs": (FIXTURES / "edits.mjs").read_bytes(),
    }
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {
            "id": "example.app",
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
        "prepared": {n: hashlib.sha256(d).hexdigest() for n, d in members.items()},
    }).encode()
    return {"manifest.json": manifest, "application.umf.json": source, **members}


class Worker(AppWorkerPostgres):
    """The prepared worker with its own checks, but no store: records what it would run."""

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
    """Run `batten run` on the release as far as its server, drive it with `calls` and
    return the inputs that reached the worker."""
    seen: list[dict[str, object]] = []

    def worker(*given: Any) -> Worker:
        built = Worker(*given)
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

    (tmp_path / "data").mkdir()  # an admitted store's directory, for the audit log
    monkeypatch.setattr(_app_cli, "AppWorkerPostgres", worker)
    monkeypatch.setattr(_app_cli, "ReadyServer", Server)
    args = argparse.Namespace(
        data=tmp_path / "data",
        port=PORT,
        init=False,
        readmit=False,
        prepared=None,
        prepared_sha256=None,
        profile=None,
        allow_ungated_network=UNGATED,
        max_request_bytes=max_request_bytes,
        operation=None,
        actor=None,
    )
    assert await run_bundled_app(args, release()) == 0
    return seen


def body(inputs: dict[str, str]) -> bytes:
    """The request body as a browser sends it: UTF-8, not escaped."""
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
    """A batch of typed edit operations, sent as one JSON string."""
    return json.dumps(
        [
            {"op": "set", "path": f"/screens/{n}/title", "value": text}
            for n in range(count)
        ],
        ensure_ascii=False,
    )


@needs_node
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


@needs_node
async def test_the_operator_may_raise_the_request_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies: list[httpx.Response] = []

    async def calls(http: httpx.AsyncClient) -> None:
        replies.append(await call(http, "note", {"text": "x" * 40_000}))
        replies.append(await call(http, "note", {"text": "x" * 300_000}))

    seen = await serve(tmp_path, monkeypatch, calls, max_request_bytes=262_144)
    assert replies[0].status_code == 200
    assert replies[1].status_code == 400  # over the operator's bound: never parsed
    assert [len(str(s["text"])) for s in seen] == [40_000]


@needs_node
async def test_a_large_call_without_a_hook_is_refused_by_the_worker(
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


@needs_node
async def test_a_hook_takes_a_large_call_and_proceeds_with_small_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies: list[httpx.Response] = []
    # About 0.7 MiB in the body; each two-byte character is six in the hook's `start`
    # message, so this needs the hook bound raised with the request bound.
    batch = edits(2_000, "é" * 160)

    async def calls(http: httpx.AsyncClient) -> None:
        replies.append(await call(http, "save", {"edits": batch}))
        replies.append(await call(http, "save", {"edits": batch, "forward": "all"}))

    seen = await serve(
        tmp_path, monkeypatch, calls, max_request_bytes=MAX_REQUEST_BYTES
    )
    assert len(body({"edits": batch})) <= MAX_REQUEST_BYTES
    assert len(json.dumps({"edits": batch})) > 1_048_576  # the hook's default bound
    assert replies[0].status_code == 200, replies[0].text
    assert seen == [{"count": "2000"}]
    # Passed on unchanged, the batch is more than the worker may take.
    assert replies[1].status_code == 400
    assert replies[1].json()["code"] == "inputs_too_large"


def test_the_request_bound_is_the_operators_within_a_range() -> None:
    assert request_bytes(None) == REQUEST_BYTES == 16_384
    assert request_bytes(MAX_REQUEST_BYTES) == 1_048_576
    for given in (REQUEST_BYTES - 1, MAX_REQUEST_BYTES + 1, 0, -1):
        with pytest.raises(ValueError, match="--max-request-bytes"):
            request_bytes(given)
    assert hook_message_bytes(REQUEST_BYTES) == 1_048_576
    assert hook_message_bytes(MAX_REQUEST_BYTES) == 4 * 1_048_576


def test_the_worker_takes_inputs_up_to_its_reserve() -> None:
    envelope = len(json.dumps({"operation": "note", "inputs": {"text": ""}}))
    room = INPUT_RESERVE - envelope
    assert inputs_fit("note", {"text": "x" * room})
    assert not inputs_fit("note", {"text": "x" * (room + 1)})
    # Measured as the worker's message carries it: non-ASCII is escaped.
    assert not inputs_fit("note", {"text": "é" * (room // 6 + 1)})


def test_a_hosted_worker_keeps_no_input_reserve() -> None:
    from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres

    assert AppWorkerPostgres.bounds_inputs and not HostedWorkerPostgres.bounds_inputs
