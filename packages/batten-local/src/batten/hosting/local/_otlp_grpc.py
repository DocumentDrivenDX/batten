"""The OTLP/gRPC transport for the audit export, for a collector with no HTTP receiver.

A Databricks App's own collector is one: it listens for gRPC on loopback only."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import urlsplit

import grpc
from google.protobuf import json_format
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2 as logs
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as traces

Frame = dict[str, object]

# The codes OTLP lets a client send again; an unavailable collector is "unreachable".
RETRYABLE = {
    "grpc_cancelled",
    "grpc_deadline_exceeded",
    "grpc_resource_exhausted",
    "grpc_aborted",
    "grpc_out_of_range",
    "grpc_data_loss",
}
_PACKAGE = "/opentelemetry.proto.collector"
_CALLS: Mapping[str, tuple[str, Any, Any, str]] = {
    "traces": (
        f"{_PACKAGE}.trace.v1.TraceService/Export",
        traces.ExportTraceServiceRequest,
        traces.ExportTraceServiceResponse,
        "rejected_spans",
    ),
    "logs": (
        f"{_PACKAGE}.logs.v1.LogsService/Export",
        logs.ExportLogsServiceRequest,
        logs.ExportLogsServiceResponse,
        "rejected_log_records",
    ),
}
_IDS = {"traceId", "spanId", "parentSpanId"}


def _protobuf_json(value: object) -> object:
    """OTLP's JSON writes ids in hex; protobuf's JSON mapping reads bytes as base64."""
    if isinstance(value, dict):
        items = cast("Frame", value)
        return {
            key: base64.b64encode(bytes.fromhex(str(item))).decode()
            if key in _IDS
            else _protobuf_json(item)
            for key, item in items.items()
        }
    if isinstance(value, list):
        return [_protobuf_json(item) for item in cast("list[object]", value)]
    return value


class GrpcSender:
    def __init__(self, endpoint: str, headers: Mapping[str, str]) -> None:
        url = urlsplit(endpoint)
        secure = url.scheme == "https"
        target = url.netloc if url.port else f"{url.netloc}:{443 if secure else 4317}"
        self._channel = (
            grpc.secure_channel(target, grpc.ssl_channel_credentials())
            if secure
            else grpc.insecure_channel(target, options=[("grpc.enable_http_proxy", 0)])
        )
        self._metadata = tuple((name.lower(), value) for name, value in headers.items())

    def send(
        self, signal: str, body: Frame, count: int, timeout: float
    ) -> tuple[str | None, int]:
        """The failure code, if any, and how many of `count` frames are lost for good."""
        method, request, response, rejected = _CALLS[signal]
        call = self._channel.unary_unary(
            method,
            request_serializer=request.SerializeToString,
            response_deserializer=response.FromString,
        )
        message = json_format.ParseDict(_protobuf_json(body), request())
        try:
            reply = call(message, timeout=timeout, metadata=self._metadata)
        except grpc.RpcError as error:
            status = cast("grpc.Call", error).code()
            if status is grpc.StatusCode.UNAVAILABLE:
                return "unreachable", 0
            code = f"grpc_{status.name.lower()}"
            return code, 0 if code in RETRYABLE else count
        return None, min(count, max(0, getattr(reply.partial_success, rejected)))

    def close(self) -> None:
        self._channel.close()
