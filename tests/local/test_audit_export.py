"""Audit facts on local frames, ingress denials and the OTLP copy (CONTRACT-001)."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from batten.asgi import IngressDenials, LocalIdentities, create_app
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
    audit_facts,
    call_facts,
    correlated,
    surfaced,
)
from batten.hosting.local import _otlp
from batten.hosting.local._observations import LocalObservations
from batten.runtime import Host, create_host
from starlette.testclient import TestClient

TRACE, SPAN = "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331"
HEADER = f"00-{TRACE}-{SPAN}-00"
ORIGIN = "http://127.0.0.1:8820"
OPERATIONS = (
    Operation("read", False, attributes=(("workspace", "workspace_id"),)),
    Operation(
        "write", True, attributes=(("workspace", "workspace_id"), ("note", "note"))
    ),
)


class Echo:
    async def prepare(self) -> None: ...
    async def aclose(self) -> None: ...

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        return OperationOutcome("succeeded", "", {})


def people() -> LocalIdentities:
    return LocalIdentities(
        {
            name: {"profile": {"name": name}, "operations": allowed}
            for name, allowed in (("alex", ["read"]), ("blake", ["read", "write"]))
        },
        max_sessions=8,
        ttl_seconds=60.0,
    )


def host_for(identities: LocalIdentities, log: LocalObservations) -> Host:
    return create_host(
        HostConfig(ArtifactRef("app-1", "d" * 64), OPERATIONS, 4, 5.0),
        HostServices(identities, log, Echo(), "owned"),
    )


def frames(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


async def run(
    data: Path,
    person: str,
    operation: str,
    inputs: dict[str, object],
) -> OperationOutcome:
    log = LocalObservations(data, "app-1", timeout_ms=1000)
    identities = people()
    host = host_for(identities, log)
    actor = identities.resolve(identities.login(person))
    assert actor is not None
    async with host:
        await host.admit(host.config.artifact)
        outcome = await host.invoke(OperationCall(operation, inputs, actor))
    await log.aclose()
    return outcome


async def test_a_frame_joins_its_span_and_carries_the_declared_slots(
    tmp_path: Path,
) -> None:
    with correlated([HEADER]):
        await run(tmp_path, "alex", "read", {"workspace_id": "w-1", "other": "private"})
    started, done = frames(tmp_path / "audit.jsonl")
    (span,) = frames(tmp_path / "spans.jsonl")
    assert started["attributes"] == done["attributes"] == {"workspace": "w-1"}
    assert started["trace_id"] == done["trace_id"] == span["trace_id"] == TRACE
    assert done["span_id"] == span["span_id"] and "span_id" not in started
    assert span["parent_id"] == SPAN and span["parent_remote"] is True
    assert span["attributes"]["batten.attribute.workspace"] == "w-1"
    assert "private" not in json.dumps([started, done, span])


async def test_a_denied_call_has_its_code_slots_and_a_span(tmp_path: Path) -> None:
    outcome = await run(tmp_path, "alex", "write", {"workspace_id": "w-2"})
    (frame,) = frames(tmp_path / "audit.jsonl")
    (span,) = frames(tmp_path / "spans.jsonl")
    assert (outcome.status, frame["status"], frame["code"]) == ("denied",) * 3
    assert frame["attributes"] == {"workspace": "w-2"}
    assert frame["omitted"] == ["note"]
    assert frame["span_id"] == span["span_id"]


@pytest.mark.parametrize("value", ["", "x" * 129, "a\nb", {"a": 1}, 1.5, None, 2**63])
async def test_a_value_that_is_not_a_short_scalar_is_named_not_copied(
    tmp_path: Path, value: object
) -> None:
    await run(tmp_path, "blake", "write", {"workspace_id": "w", "note": value})
    for frame in frames(tmp_path / "audit.jsonl"):
        assert frame["attributes"] == {"workspace": "w"}
        assert frame["omitted"] == ["note"]


async def test_a_frame_names_the_surface_and_client_it_came_through(
    tmp_path: Path,
) -> None:
    with surfaced("mcp", "fabricated-client"):
        await run(tmp_path, "alex", "read", {"workspace_id": "w-1"})
    await run(tmp_path, "alex", "read", {"workspace_id": "w-1"})
    first, second, plain, _ = frames(tmp_path / "audit.jsonl")
    span, _ = frames(tmp_path / "spans.jsonl")
    assert (first["via"], first["client"]) == (second["via"], second["client"])
    assert (first["via"], first["client"]) == ("mcp", "fabricated-client")
    assert "via" not in plain and "client" not in plain
    assert span["attributes"]["batten.via"] == "mcp"


@pytest.mark.parametrize("client", ["", "x" * 65, "a\nb", None])
def test_a_client_name_that_is_not_short_printable_text_is_left_out(
    client: str | None,
) -> None:
    with surfaced("mcp", client):
        facts = call_facts((), {})
    assert (facts.via, facts.client) == ("mcp", None)


@pytest.mark.parametrize("via", ["", "MCP", "m cp", "x" * 17])
def test_a_surface_name_is_checked(via: str) -> None:
    with pytest.raises(ValueError), surfaced(via):
        pass
    assert audit_facts() is None


@pytest.mark.parametrize(
    "slots",
    [
        (("Bad", "x"),),
        (("a", ""),),
        (("a", "x"), ("a", "y")),
        tuple((f"s{n}", "x") for n in range(9)),
    ],
)
def test_invalid_slots_refuse_construction(slots: tuple[tuple[str, str], ...]) -> None:
    with pytest.raises(ValueError, match="slots"):
        Operation("read", False, attributes=slots)


@pytest.mark.parametrize(
    "header",
    [
        [],
        [HEADER, HEADER],
        ["01" + HEADER[2:]],
        [HEADER + "-x"],
        [f"00-{'0' * 32}-{SPAN}-01"],
        [f"00-{TRACE}-{'0' * 16}-01"],
    ],
)
async def test_an_unusable_traceparent_starts_a_local_trace(
    tmp_path: Path, header: list[str]
) -> None:
    with correlated(header):
        await run(tmp_path, "alex", "read", {"workspace_id": "w"})
    (span,) = frames(tmp_path / "spans.jsonl")
    assert span["trace_id"] != TRACE and span["parent_id"] is None


def test_http_joins_the_trace_and_audits_ingress_denials(tmp_path: Path) -> None:
    log = LocalObservations(tmp_path, "app-1", timeout_ms=1000)
    app = create_app(
        host_for(people(), log), people_ := people(), tmp_path, origin=ORIGIN,
        max_body_bytes=4096,
    )  # fmt: skip
    body = {"inputs": {"workspace_id": "w"}}
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 1)) as client:
        post = client.post
        sent = {"origin": ORIGIN, "traceparent": HEADER}
        assert post("/api/operations/read", json=body, headers=sent).status_code == 403
        client.cookies.set("batten_local", people_.login("alex") or "")
        changed = post(
            "/api/operations/read",
            json=body,
            headers={**sent, "x-batten-actor": "blake"},
        )
        assert changed.status_code == 409
    missing, switched = frames(tmp_path / "audit.jsonl")
    assert (missing["actor"], missing["status"]) == ("unauthenticated", "no_session")
    assert (switched["actor"], switched["status"]) == ("alex", "actor_changed")
    assert missing["trace_id"] == TRACE


async def test_repeated_denials_are_bounded_and_counted(tmp_path: Path) -> None:
    log, now = (
        LocalObservations(tmp_path, "app-1", timeout_ms=1000),
        0.0,
    )
    denials = IngressDenials(log, monotonic=lambda: now)
    for _ in range(25):
        await denials.refuse("no_session")
    now = 61.0
    await denials.refuse("no_session")
    written = frames(tmp_path / "audit.jsonl")
    assert len(written) == 11
    assert written[9]["attributes"] == {"limit_reached": True}
    assert written[10]["attributes"] == {"suppressed": 15}
    await log.aclose()


class Collector(ThreadingHTTPServer):
    """A fake OTLP/HTTP collector on loopback."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.status, self.reply = 200, b"{}"
        self.requests: list[tuple[str, str | None, dict[str, Any]]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def records(self, path: str) -> list[dict[str, Any]]:
        outer, scope, inner = {
            "/v1/logs": ("resourceLogs", "scopeLogs", "logRecords"),
            "/v1/traces": ("resourceSpans", "scopeSpans", "spans"),
        }[path]
        return [
            record
            for target, _, body in self.requests
            if target == path
            for resource in body[outer]
            for group in resource[scope]
            for record in group[inner]
        ]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = self.server
        assert isinstance(server, Collector)
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        server.requests.append((self.path, self.headers["x-key"], body))
        self.send_response(server.status)
        if server.status == 302:
            self.send_header("location", "/elsewhere")
        self.send_header("content-length", str(len(server.reply)))
        self.end_headers()
        self.wfile.write(server.reply)

    def log_message(self, format: str, *args: object) -> None: ...


@pytest.fixture
def collector(monkeypatch: pytest.MonkeyPatch) -> Iterator[Collector]:
    server = Collector()
    monkeypatch.setenv("BATTEN_OTLP_ENDPOINT", server.url)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


def values(record: dict[str, Any]) -> dict[str, Any]:
    return {a["key"]: next(iter(a["value"].values())) for a in record["attributes"]}


async def test_frames_and_spans_reach_the_collector(
    tmp_path: Path, collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATTEN_OTLP_HEADERS", "x-key=fabricated%20key")
    await run(tmp_path, "alex", "write", {"workspace_id": "w-9"})
    (log,), (span,) = collector.records("/v1/logs"), collector.records("/v1/traces")
    assert {key for _, key, _ in collector.requests} == {"fabricated key"}
    assert (log["traceId"], log["spanId"]) == (span["traceId"], span["spanId"])
    sent = values(log)
    assert sent["batten.code"] == "denied" and sent["batten.mutation"] is True
    assert sent["batten.attribute.workspace"] == "w-9"
    assert sent["batten.omitted"] == {"values": [{"stringValue": "note"}]}
    assert values(span)["batten.attribute.workspace"] == "w-9"
    assert [f["type"] for f in frames(tmp_path / "audit.jsonl")] == ["audit"]


@pytest.mark.parametrize(
    ("status", "code"), [(503, "http_503"), (400, "http_400"), (302, "http_302")]
)
async def test_a_failing_collector_is_visible_and_never_fails_a_call(
    tmp_path: Path, collector: Collector, status: int, code: str
) -> None:
    collector.status = status
    outcome = await run(tmp_path, "alex", "read", {})
    assert outcome.status == "succeeded"
    written = frames(tmp_path / "audit.jsonl")
    assert len([f for f in written if f["type"] == "audit"]) == 2
    notes = [f for f in written if f["type"] == "export" and f["signal"] == "logs"]
    assert (notes[0]["status"], notes[0]["code"]) == ("failing", code)
    assert (notes[-1]["status"], notes[-1]["dropped"]) == ("stopped", 2)
    assert all(path != "/elsewhere" for path, _, _ in collector.requests)


async def test_a_recovered_collector_gets_the_waiting_frames(
    tmp_path: Path, collector: Collector
) -> None:
    collector.status = 503
    notes: list[dict[str, object]] = []
    export = _otlp.OtlpExport(
        _otlp.OtlpSettings(collector.url), "app-1", notes.append, interval=0.01
    )
    frame: dict[str, object] = {"type": "audit", "status": "succeeded", "at_ns": 1}
    export.offer([frame] * (_otlp.QUEUE + 5))
    for _ in range(500):
        if notes:
            break
        await asyncio.sleep(0.01)
    collector.requests.clear()
    collector.status = 200
    for _ in range(500):
        if notes[-1]["status"] == "delivering":
            break
        await asyncio.sleep(0.01)
    await asyncio.to_thread(export.close)
    assert notes[0] == {
        "type": "export",
        "signal": "logs",
        "status": "failing",
        "dropped": 5,
        "code": "http_503",
    }
    assert notes[-1]["status"] == "delivering" and notes[-1]["dropped"] == 5
    assert len(collector.records("/v1/logs")) >= _otlp.QUEUE


async def test_a_partial_success_counts_as_lost(
    tmp_path: Path, collector: Collector
) -> None:
    collector.reply = b'{"partialSuccess":{"rejectedLogRecords":"1"}}'
    await run(tmp_path, "alex", "read", {})
    notes = [f for f in frames(tmp_path / "audit.jsonl") if f["type"] == "export"]
    assert notes and all(f["signal"] == "logs" for f in notes)


def slow_export(
    monkeypatch: pytest.MonkeyPatch, outcome: tuple[str | None, int]
) -> tuple[_otlp.OtlpExport, list[dict[str, object]], threading.Event]:
    """An export whose post outlasts the wait for it at shutdown."""
    notes: list[dict[str, object]] = []
    started, release = threading.Event(), threading.Event()
    export = _otlp.OtlpExport(
        _otlp.OtlpSettings("http://127.0.0.1:1"), "app-1", notes.append
    )

    def post(signal: str, batch: list[dict[str, object]]) -> tuple[str | None, int]:
        started.set()
        assert release.wait(10)
        return outcome

    monkeypatch.setattr(export, "_post", post)
    monkeypatch.setattr(_otlp, "TIMEOUT_SECONDS", 0.01)
    export.offer([{"type": "audit", "at_ns": 1}] * (_otlp.BATCH + 3))
    assert started.wait(10)
    return export, notes, release


@pytest.mark.parametrize(
    ("outcome", "lost"),
    [((None, 0), 3), ((None, 2), 5), (("http_503", 0), 3 + _otlp.BATCH)],
)
def test_a_post_that_outlasts_shutdown_is_counted_once_and_by_its_own_result(
    monkeypatch: pytest.MonkeyPatch, outcome: tuple[str | None, int], lost: int
) -> None:
    export, notes, release = slow_export(monkeypatch, outcome)
    export.close()
    stopped = {"type": "export", "signal": "logs", "status": "stopped"}
    assert notes == [{**stopped, "dropped": 3, "in_flight": _otlp.BATCH}]
    release.set()
    assert export._thread is not None
    export._thread.join(10)
    assert not export._thread.is_alive()
    code = {} if outcome[0] is None else {"code": outcome[0]}
    assert notes[1:] == [{**stopped, "dropped": lost, **code}]


def test_frames_in_flight_still_count_against_the_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    export, notes, release = slow_export(monkeypatch, (None, 0))
    export.offer([{"type": "audit", "at_ns": 1}] * _otlp.QUEUE)
    monkeypatch.setattr(_otlp, "TIMEOUT_SECONDS", 5.0)
    release.set()
    export.close()
    assert export._thread is not None
    export._thread.join(10)
    assert notes[-1]["dropped"] == _otlp.BATCH + 3


@pytest.mark.parametrize(
    "environment",
    [
        {"BATTEN_OTLP_ENDPOINT": "http://collector.example"},
        {"BATTEN_OTLP_ENDPOINT": ""},
        {"BATTEN_OTLP_ENDPOINT": "https://user:secret@collector.example"},
        {
            "BATTEN_OTLP_ENDPOINT": "https://collector.example",
            "BATTEN_OTLP_HEADERS": "x-key=secret%0d%0aother: 1",
        },
    ],
)
def test_invalid_operator_settings_refuse_without_echo(
    tmp_path: Path, environment: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match="BATTEN_OTLP") as refused:
        LocalObservations(tmp_path, "app-1", timeout_ms=1000)
    assert "secret" not in str(refused.value)


async def test_capture_outside_the_host_still_exports(
    tmp_path: Path, collector: Collector
) -> None:
    """Agent and capability frames use `capture` alone, with no facts."""
    log = LocalObservations(
        tmp_path,
        "app-1",
        timeout_ms=1000,
    )
    await log.capture(Actor("alex"), "agent:model_call:desk", "s-1", "ok in=3", False)
    await log.aclose()
    (record,) = collector.records("/v1/logs")
    assert values(record)["batten.operation"] == "agent:model_call:desk"
