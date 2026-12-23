"""Owned OpenTelemetry provider and durable, redacted local audit capture."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import TypeVar

from batten.contracts import Actor, AuditFacts, audit_facts
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from ._otlp import OtlpExport, operator_settings

_T = TypeVar("_T")
ATTRIBUTE = "batten.attribute."
SAFE = (
    "batten.actor",
    "batten.operation",
    "batten.invocation",
    "batten.application",
    "batten.via",
)


async def settled(work: Callable[[], _T]) -> _T:
    task = asyncio.create_task(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.shield(task)
        raise


def append(path: Path, frames: list[dict[str, object]]) -> None:
    content = b"".join(
        json.dumps(frame, separators=(",", ":")).encode() + b"\n" for frame in frames
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        offset = 0
        while offset < len(content):
            written = os.write(fd, content[offset:])
            if written <= 0:
                raise OSError("capture made no progress")
            offset += written
        os.fsync(fd)
    finally:
        os.close(fd)


class SafeExporter(SpanExporter):
    def __init__(self, path: Path, export: Callable[[list[dict[str, object]]], None]):
        self.path, self.failed, self.forward = path, False, export
        self.pending: list[dict[str, object]] = []
        self.lock = Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        frames: list[dict[str, object]] = []
        for span in spans:
            context = span.context
            if context is None:
                self.failed = True
                return SpanExportResult.FAILURE
            attributes = span.attributes or {}
            safe = {
                key: attributes[key]
                for key in attributes
                if key in SAFE or key.startswith(ATTRIBUTE)
            }
            frame: dict[str, object] = {
                "type": "span",
                "name": "database"
                if span.kind == trace.SpanKind.CLIENT
                else "operation",
                "trace_id": format(context.trace_id, "032x"),
                "span_id": format(context.span_id, "016x"),
                "parent_id": format(span.parent.span_id, "016x")
                if span.parent
                else None,
                "attributes": safe,
                "start_ns": span.start_time,
                "end_ns": span.end_time,
            }
            if span.parent is not None and span.parent.is_remote:
                frame["parent_remote"] = True  # the caller's claim, not verified
            frames.append(frame)
        with self.lock:
            if len(self.pending) + len(frames) > 2048:
                self.failed = True
                return SpanExportResult.FAILURE
            self.pending.extend(frames)
        return SpanExportResult.SUCCESS

    def flush(self) -> None:
        with self.lock:
            frames, self.pending = self.pending, []
        try:
            if frames:
                append(self.path, frames)
        except OSError:
            self.failed = True
            raise RuntimeError("required span capture unavailable") from None
        self.forward(frames)

    def shutdown(self) -> None:
        self.flush()


def _ids(context: trace.SpanContext) -> tuple[str, str] | None:
    if not context.is_valid:
        return None
    return format(context.trace_id, "032x"), format(context.span_id, "016x")


def _remote_parent(facts: AuditFacts | None) -> Context | None:
    """The caller's span as parent, only where no local span is open. Sampling stays on
    whatever the caller's flags say."""
    if (
        facts is None
        or facts.traceparent is None
        or trace.get_current_span().get_span_context().is_valid
    ):
        return None
    trace_id, span_id = (int(part, 16) for part in facts.traceparent)
    remote = trace.SpanContext(trace_id, span_id, is_remote=True)
    return trace.set_span_in_context(trace.NonRecordingSpan(remote), Context())


def _facts_of(facts: AuditFacts | None) -> dict[str, object]:
    """Absent facts are absent keys. A frame captured before its call's span opened names
    the trace it will join, when that is known, and no span."""
    current = _ids(trace.get_current_span().get_span_context())
    found: dict[str, object] = {}
    if facts is None:
        ids = current
    else:
        ids = facts.trace
        if ids is None and (known := current or facts.traceparent) is not None:
            found["trace_id"] = known[0]
        if facts.code is not None:
            found["code"] = facts.code
        if facts.attributes:
            found["attributes"] = dict(facts.attributes)
        if facts.omitted:
            found["omitted"] = list(facts.omitted)
        if facts.via is not None:
            found["via"] = facts.via
        if facts.client is not None:
            found["client"] = facts.client
    if ids is not None:
        found["trace_id"], found["span_id"] = ids
    return found


class LocalObservations:
    """Required local capture, plus an optional OTLP copy that only the operator's
    environment configures and whose failure never changes a call.

    `durable`, when a host sets it, is where each audit frame is committed first: a frame it
    does not take is not captured, so the call it describes does not go ahead."""

    durable: Callable[[Mapping[str, object]], Awaitable[None]] | None = None

    def __init__(
        self,
        data: Path,
        application: str,
        *,
        timeout_ms: int,
    ):
        self.path = data / "audit.jsonl"
        self.application, self.timeout = application, timeout_ms
        settings = operator_settings()
        self.export = (
            None
            if settings is None
            else OtlpExport(
                settings, application, lambda frame: append(self.path, [frame])
            )
        )
        self.exporter = SafeExporter(data / "spans.jsonl", self._export)
        self.provider = TracerProvider(
            resource=Resource({"service.name": "batten-local"}),
            sampler=ALWAYS_ON,
            shutdown_on_exit=False,
        )
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer = self.provider.get_tracer("batten.local", "0.1.0a1")

    def _export(self, frames: list[dict[str, object]]) -> None:
        if self.export is not None:
            self.export.offer(frames)

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        facts = audit_facts()
        slots = facts.attributes if facts else {}
        span = self.tracer.start_span(
            "batten.operation",
            context=_remote_parent(facts),
            attributes={
                **{ATTRIBUTE + name: value for name, value in slots.items()},
                **({"batten.via": facts.via} if facts and facts.via else {}),
                "batten.actor": actor.subject,
                "batten.operation": operation,
                "batten.invocation": invocation,
                "batten.application": self.application,
            },
        )
        if facts is not None and facts.trace is None:
            facts.trace = _ids(span.get_span_context())
        with trace.use_span(span, end_on_exit=False):
            try:
                yield
            finally:
                await settled(span.end)

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        frame: dict[str, object] = {
            "type": "audit",
            "application": self.application,
            "actor": actor.subject,
            "operation": operation,
            "invocation": invocation,
            "status": status,
            "mutation": mutation,
            "at_ns": time.time_ns(),
            **_facts_of(audit_facts()),
        }
        if self.durable is not None:
            try:
                await self.durable(frame)
            except Exception:
                raise RuntimeError("required durable capture unavailable") from None
        await settled(lambda: append(self.path, [frame]))
        self._export([frame])
        await settled(self.exporter.flush)
        if self.exporter.failed:
            raise RuntimeError("required local capture unavailable")

    async def aclose(self) -> None:
        try:
            await settled(self.provider.shutdown)
        finally:
            if self.export is not None:
                await settled(self.export.close)
