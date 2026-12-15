"""The audit export over OTLP/gRPC, against a real gRPC server on loopback (CONTRACT-001)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import grpc
import pytest
from batten.contracts import Actor
from batten.hosting.local import _otlp
from batten.hosting.local._observations import LocalObservations
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2 as logs
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2_grpc as logs_grpc
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as traces
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2_grpc as traces_grpc

TRACE, SPAN, PARENT = "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331", "0a" * 8
SPAN_FRAME: dict[str, object] = {
    "type": "span",
    "trace_id": TRACE,
    "span_id": SPAN,
    "parent_id": PARENT,
    "name": "database",
    "start_ns": 5,
    "end_ns": 9,
    "attributes": {"batten.attribute.workspace": "w-9"},
}
AUDIT_FRAME: dict[str, object] = {
    "type": "audit",
    "actor": "alex",
    "operation": "write",
    "status": "succeeded",
    "mutation": True,
    "omitted": ["note"],
    "at_ns": 7,
    "trace_id": TRACE,
    "span_id": SPAN,
}


class Collector(logs_grpc.LogsServiceServicer, traces_grpc.TraceServiceServicer):
    def __init__(self) -> None:
        self.refusal: grpc.StatusCode | None = None
        self.rejected = 0
        self.metadata: dict[str, str] = {}
        self.logs: list[Any] = []
        self.spans: list[Any] = []
        self.server = grpc.server(ThreadPoolExecutor(2))
        logs_grpc.add_LogsServiceServicer_to_server(self, self.server)
        traces_grpc.add_TraceServiceServicer_to_server(self, self.server)
        self.url = f"http://127.0.0.1:{self.server.add_insecure_port('127.0.0.1:0')}"

    def Export(self, request: Any, context: grpc.ServicerContext) -> Any:
        self.metadata = {m.key: str(m.value) for m in context.invocation_metadata()}
        if self.refusal is not None:
            context.abort(self.refusal, "fabricated refusal")
        if isinstance(request, traces.ExportTraceServiceRequest):
            for resource in request.resource_spans:
                self.spans += [s for g in resource.scope_spans for s in g.spans]
            return traces.ExportTraceServiceResponse()
        for resource in request.resource_logs:
            self.logs += [r for g in resource.scope_logs for r in g.log_records]
        reply = logs.ExportLogsServiceResponse()
        reply.partial_success.rejected_log_records = self.rejected
        return reply


@pytest.fixture
def collector() -> Iterator[Collector]:
    fake = Collector()
    fake.server.start()
    yield fake
    fake.server.stop(None).wait()


def export_to(url: str, notes: list[dict[str, object]]) -> _otlp.OtlpExport:
    settings = _otlp.OtlpSettings(url, {"X-Key": "fabricated key"}, _otlp.GRPC)
    return _otlp.OtlpExport(settings, "app-1", notes.append, interval=0.01)


def test_frames_and_spans_arrive_with_their_ids_and_values(
    collector: Collector,
) -> None:
    notes: list[dict[str, object]] = []
    export = export_to(collector.url, notes)
    export.offer([AUDIT_FRAME, SPAN_FRAME])
    export.close()
    (log,), (span,) = collector.logs, collector.spans
    assert (log.trace_id.hex(), log.span_id.hex()) == (TRACE, SPAN)
    assert (span.trace_id.hex(), span.span_id.hex()) == (TRACE, SPAN)
    assert span.parent_span_id.hex() == PARENT
    assert (span.name, span.start_time_unix_nano, span.kind) == (
        "batten.database",
        5,
        3,
    )
    sent = {a.key: a.value for a in log.attributes}
    assert sent["batten.actor"].string_value == "alex"
    assert sent["batten.mutation"].bool_value is True
    assert sent["batten.omitted"].array_value.values[0].string_value == "note"
    assert collector.metadata["x-key"] == "fabricated key"
    assert notes == []


@pytest.mark.parametrize(
    ("refusal", "code", "lost"),
    [
        (grpc.StatusCode.INVALID_ARGUMENT, "grpc_invalid_argument", 2),
        (grpc.StatusCode.UNAUTHENTICATED, "grpc_unauthenticated", 2),
        (grpc.StatusCode.RESOURCE_EXHAUSTED, "grpc_resource_exhausted", 2),
        (grpc.StatusCode.UNAVAILABLE, "unreachable", 2),
    ],
)
def test_a_refusal_is_stated_and_its_frames_counted(
    collector: Collector, refusal: grpc.StatusCode, code: str, lost: int
) -> None:
    collector.refusal = refusal
    notes: list[dict[str, object]] = []
    export = export_to(collector.url, notes)
    export.offer([AUDIT_FRAME] * 2)
    export.close()
    assert (notes[0]["status"], notes[0]["code"]) == ("failing", code)
    assert notes[-1]["dropped"] == lost


async def test_a_recovered_collector_gets_the_waiting_frames(
    collector: Collector,
) -> None:
    collector.refusal = grpc.StatusCode.UNAVAILABLE
    notes: list[dict[str, object]] = []
    export = export_to(collector.url, notes)
    export.offer([AUDIT_FRAME] * 3)
    for _ in range(500):
        if notes:
            break
        await asyncio.sleep(0.01)
    collector.refusal = None
    for _ in range(500):
        if notes[-1]["status"] == "delivering":
            break
        await asyncio.sleep(0.01)
    await asyncio.to_thread(export.close)
    assert (notes[-1]["status"], notes[-1]["dropped"]) == ("delivering", 0)
    assert len(collector.logs) == 3


def test_a_partial_success_counts_as_lost(collector: Collector) -> None:
    collector.rejected = 1
    notes: list[dict[str, object]] = []
    export = export_to(collector.url, notes)
    export.offer([AUDIT_FRAME] * 3)
    export.close()
    assert notes[-1]["dropped"] == 1


async def test_the_operator_setting_selects_grpc(
    tmp_path: Path, collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATTEN_OTLP_ENDPOINT", collector.url)
    monkeypatch.setenv("BATTEN_OTLP_PROTOCOL", "grpc")
    log = LocalObservations(tmp_path, "app-1", timeout_ms=1000)
    await log.capture(Actor("alex"), "read", "i-1", "succeeded", False)
    await log.aclose()
    assert len(collector.logs) == 1


@pytest.mark.parametrize(
    ("endpoint", "protocol"),
    [
        ("http://127.0.0.1:4314", "http/protobuf"),
        ("http://127.0.0.1:4314/v1", "grpc"),
        ("http://collector.example:4317", "grpc"),
    ],
)
def test_an_invalid_grpc_setting_refuses_the_start(
    tmp_path: Path, endpoint: str, protocol: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATTEN_OTLP_ENDPOINT", endpoint)
    monkeypatch.setenv("BATTEN_OTLP_PROTOCOL", protocol)
    with pytest.raises(ValueError, match="BATTEN_OTLP"):
        LocalObservations(tmp_path, "app-1", timeout_ms=1000)


@pytest.mark.parametrize("name", ["custom-bin", "Custom-BIN", "grpc-timeout", "x!key"])
def test_a_name_grpc_cannot_send_refuses_the_start(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATTEN_OTLP_ENDPOINT", "http://127.0.0.1:4314")
    monkeypatch.setenv("BATTEN_OTLP_HEADERS", f"{name}=fabricated-secret")
    LocalObservations(tmp_path, "app-1", timeout_ms=1000)  # HTTP can send it
    monkeypatch.setenv("BATTEN_OTLP_PROTOCOL", "grpc")
    with pytest.raises(ValueError, match="BATTEN_OTLP_HEADERS") as refused:
        LocalObservations(tmp_path, "app-1", timeout_ms=1000)
    assert "secret" not in str(refused.value)


def test_grpc_without_its_extra_refuses_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATTEN_OTLP_ENDPOINT", "http://127.0.0.1:4314")
    monkeypatch.setenv("BATTEN_OTLP_PROTOCOL", "grpc")
    monkeypatch.delitem(sys.modules, "batten.hosting.local._otlp_grpc", raising=False)
    monkeypatch.setitem(sys.modules, "grpc", None)
    with pytest.raises(ValueError, match="otlp-grpc"):
        LocalObservations(tmp_path, "app-1", timeout_ms=1000)
