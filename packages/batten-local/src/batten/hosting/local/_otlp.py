"""An operator-configured OTLP copy of audit frames and spans: HTTP with JSON, or gRPC.

It reads only the redacted frames the host has already written locally, so nothing reaches a
collector that is not in `audit.jsonl` or `spans.jsonl`. Delivery is best effort: the queue is
bounded, a failure never changes a call's outcome, and the local log states what was lost."""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.request
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import Condition, Lock, Thread
from typing import Protocol, cast
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit

Frame = dict[str, object]
Sent = tuple[str | None, int]

JSON, GRPC = "http/json", "grpc"
QUEUE = 2048
BATCH = 256
TIMEOUT_SECONDS = 5.0
MAX_BACKOFF_SECONDS = 30.0
MAX_REPLY = 65_536
RETRYABLE = {429, 502, 503, 504}
REJECTED = {"traces": "rejectedSpans", "logs": "rejectedLogRecords"}
# A gRPC name is sent in lower case, `grpc-` is gRPC's own, and a `-bin` value is bytes.
_METADATA = re.compile(r"(?!grpc-)[a-z0-9_.-]+(?<!-bin)")
_HEADER = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")


@dataclass(frozen=True)
class OtlpSettings:
    endpoint: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    protocol: str = JSON


def operator_settings() -> OtlpSettings | None:
    """`BATTEN_OTLP_ENDPOINT` turns the export on; `BATTEN_OTLP_HEADERS` is `name=value`
    pairs, comma separated and percent-encoded; `BATTEN_OTLP_PROTOCOL` is `http/json` (the
    default) or `grpc`. An invalid value refuses the host's start and is never echoed."""
    try:
        endpoint = os.environ["BATTEN_OTLP_ENDPOINT"].rstrip("/")
    except KeyError:
        return None
    try:
        raw = os.environ["BATTEN_OTLP_HEADERS"]
    except KeyError:
        raw = ""
    try:
        protocol = os.environ["BATTEN_OTLP_PROTOCOL"]
    except KeyError:
        protocol = JSON
    if protocol not in {JSON, GRPC}:
        raise ValueError("BATTEN_OTLP_PROTOCOL must be http/json or grpc")
    url = urlsplit(endpoint)
    loopback = url.hostname in {"127.0.0.1", "::1", "localhost"}
    if (
        not url.hostname
        or not (url.scheme == "https" or (url.scheme == "http" and loopback))
        or url.username is not None
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "BATTEN_OTLP_ENDPOINT must be an https URL, or http on loopback"
        )
    if protocol == GRPC and url.path:
        raise ValueError("BATTEN_OTLP_ENDPOINT has no path when the protocol is grpc")
    headers: dict[str, str] = {}
    for item in filter(None, (part.strip() for part in raw.split(","))):
        name, separator, encoded = item.partition("=")
        value = unquote(encoded)
        if (
            not separator
            or _HEADER.fullmatch(name) is None
            or not value.isascii()
            or not value.isprintable()
        ):
            raise ValueError("BATTEN_OTLP_HEADERS must be name=value pairs")
        if protocol == GRPC and _METADATA.fullmatch(name.lower()) is None:
            raise ValueError("BATTEN_OTLP_HEADERS has a name that gRPC cannot send")
        headers[name] = value
    return OtlpSettings(endpoint, headers, protocol)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # the credentials in the headers are for the configured endpoint


def _value(value: object) -> Frame:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, (list, tuple)):
        items = cast("list[object]", value)
        return {"arrayValue": {"values": [_value(item) for item in items]}}
    return {"stringValue": str(value)}


def _attributes(values: Mapping[str, object]) -> list[Frame]:
    return [{"key": key, "value": _value(value)} for key, value in values.items()]


def _span(frame: Frame) -> Frame:
    record: Frame = {
        "traceId": frame["trace_id"],
        "spanId": frame["span_id"],
        "name": "batten." + str(frame["name"]),
        "kind": 3 if frame["name"] == "database" else 1,
        "startTimeUnixNano": str(frame["start_ns"]),
        "endTimeUnixNano": str(frame["end_ns"]),
        "attributes": _attributes(cast("Mapping[str, object]", frame["attributes"])),
    }
    if frame["parent_id"] is not None:
        record["parentSpanId"] = frame["parent_id"]
    return record


def _log(frame: Frame) -> Frame:
    slots = cast("Mapping[str, object]", frame.get("attributes", {}))
    values = {
        "batten." + key: frame[key]
        for key in (
            "application",
            "actor",
            "operation",
            "invocation",
            "status",
            "mutation",
            "code",
            "omitted",
            "via",
            "client",
        )
        if key in frame
    } | {"batten.attribute." + key: value for key, value in slots.items()}
    record: Frame = {
        "timeUnixNano": str(frame["at_ns"]),
        "observedTimeUnixNano": str(frame["at_ns"]),
        "severityNumber": 9,
        "severityText": "INFO",
        "body": {"stringValue": "batten.audit"},
        "attributes": _attributes(values),
    }
    if "trace_id" in frame:
        record["traceId"] = frame["trace_id"]
    if "span_id" in frame:
        record["spanId"] = frame["span_id"]
    return record


def encode(signal: str, frames: list[Frame], application: str) -> Frame:
    resource = {
        "attributes": _attributes({
            "service.name": "batten",
            "batten.application": application,
        })
    }
    scope = {"name": "batten.audit"}
    if signal == "traces":
        return {
            "resourceSpans": [
                {
                    "resource": resource,
                    "scopeSpans": [{"scope": scope, "spans": [*map(_span, frames)]}],
                }
            ]
        }
    return {
        "resourceLogs": [
            {
                "resource": resource,
                "scopeLogs": [{"scope": scope, "logRecords": [*map(_log, frames)]}],
            }
        ]
    }


class Sender(Protocol):
    def send(self, signal: str, body: Frame, count: int, timeout: float) -> Sent:
        """The failure code, if any, and how many of `count` frames are lost for good."""
        ...

    def close(self) -> None: ...


class _HttpSender:
    def __init__(self, settings: OtlpSettings) -> None:
        self._settings = settings
        self._opener = urllib.request.build_opener(_NoRedirect())

    def send(self, signal: str, body: Frame, count: int, timeout: float) -> Sent:
        request = urllib.request.Request(
            f"{self._settings.endpoint}/v1/{signal}",
            data=json.dumps(body, separators=(",", ":")).encode(),
            headers={**self._settings.headers, "content-type": "application/json"},
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                return None, _rejected(signal, response.read(MAX_REPLY), count)
        except HTTPError as error:
            error.close()
            return f"http_{error.code}", 0 if error.code in RETRYABLE else count
        except (OSError, http.client.HTTPException):
            return "unreachable", 0

    def close(self) -> None: ...


def _sender(settings: OtlpSettings) -> Sender:
    if settings.protocol == JSON:
        return _HttpSender(settings)
    try:
        from ._otlp_grpc import GrpcSender
    except ModuleNotFoundError as missing:
        raise ValueError(
            "BATTEN_OTLP_PROTOCOL=grpc needs the `otlp-grpc` extra"
        ) from missing
    return GrpcSender(settings.endpoint, settings.headers)


class OtlpExport:
    """One background thread posts queued frames. While a signal cannot be delivered its
    frames wait in the queue, and frames that do not fit are counted as dropped. `note`
    writes the state changes to the local audit log."""

    def __init__(
        self,
        settings: OtlpSettings,
        application: str,
        note: Callable[[Frame], None],
        *,
        interval: float = 1.0,
    ) -> None:
        self._application, self._note = application, note
        self._sender = _sender(settings)
        self._interval = interval
        self._queues: dict[str, deque[Frame]] = {"traces": deque(), "logs": deque()}
        self._dropped = {"traces": 0, "logs": 0}
        self._reported = {"traces": 0, "logs": 0}
        self._failing: dict[str, str | None] = {"traces": None, "logs": None}
        self._in_flight = {"traces": 0, "logs": 0}
        self._ready, self._notes = Condition(), Lock()
        self._closing = self._stopped = False
        self._thread: Thread | None = None

    def offer(self, frames: list[Frame]) -> None:
        """Never blocks on the network."""
        if not frames:
            return
        with self._ready:
            for frame in frames:
                signal = "traces" if frame["type"] == "span" else "logs"
                held = len(self._queues[signal]) + self._in_flight[signal]
                if self._closing or held >= QUEUE:
                    self._dropped[signal] += 1
                else:
                    self._queues[signal].append(frame)
            if self._thread is None and not self._closing:
                self._thread = Thread(
                    target=self._work, name="batten-otlp", daemon=True
                )
                self._thread.start()
            self._ready.notify()

    def close(self) -> None:
        """Try each remaining batch once within the request timeouts, then state the loss.

        A post that outlasts the wait still belongs to the worker: it is stated as
        `in_flight`, not as lost, and the worker writes how it ended."""
        with self._ready:
            self._closing = True
            self._ready.notify()
        if self._thread is not None:
            self._thread.join(4 * TIMEOUT_SECONDS)
        with self._ready:
            self._stopped = True
            for signal, queue in self._queues.items():
                self._dropped[signal] += len(queue)
                queue.clear()
            unsettled = [
                signal
                for signal in self._queues
                if self._in_flight[signal]
                or self._dropped[signal] > self._reported[signal]
            ]
        for signal in unsettled:
            self._report(signal, "stopped", self._failing[signal])

    def _report(self, signal: str, status: str, code: str | None) -> None:
        with self._notes:  # a later line never states an earlier count
            with self._ready:
                self._reported[signal] = self._dropped[signal]
                frame: Frame = {
                    "type": "export",
                    "signal": signal,
                    "status": status,
                    "dropped": self._dropped[signal],
                }
                if self._in_flight[signal]:
                    frame["in_flight"] = self._in_flight[signal]
            try:
                self._note(frame if code is None else {**frame, "code": code})
            except OSError:
                pass  # required capture reports its own failure to the next call

    def _work(self) -> None:
        try:
            self._run()
        finally:
            self._sender.close()

    def _run(self) -> None:
        delay = self._interval
        while True:
            with self._ready:
                self._ready.wait_for(
                    lambda: self._closing or any(self._queues.values())
                )
                if not any(self._queues.values()):
                    return
            delivered = [self._drain(signal) for signal in self._queues]
            if self._closing and not all(delivered):
                return
            delay = (
                self._interval
                if all(delivered)
                else min(delay * 2, MAX_BACKOFF_SECONDS)
            )
            with self._ready:
                # Gather a batch, or wait out a failing collector.
                self._ready.wait_for(lambda: self._closing, timeout=delay)

    def _take(self, signal: str) -> list[Frame]:
        """Move the next batch out of the queue; only the worker settles it."""
        with self._ready:
            queue = self._queues[signal]
            batch = [queue.popleft() for _ in range(min(BATCH, len(queue)))]
            self._in_flight[signal] = len(batch)
            return batch

    def _settle(self, signal: str, batch: list[Frame], retry: bool, lost: int) -> bool:
        """Put back what may be retried, or count what is lost. True once the host stopped."""
        with self._ready:
            self._in_flight[signal] = 0
            if retry and not self._stopped:
                self._queues[signal].extendleft(reversed(batch))
            else:
                self._dropped[signal] += len(batch) if retry else lost
            return self._stopped

    def _drain(self, signal: str) -> bool:
        """Post this signal's queue. False when the collector should be tried again later."""
        while batch := self._take(signal):
            code, lost = self._post(signal, batch)
            retry = code is not None and lost == 0
            if self._settle(signal, batch, retry, lost):
                self._report(signal, "stopped", code)
                return False
            if code is not None:
                self._fail(signal, code)
                if retry:
                    return False
            elif (
                self._failing[signal] is not None
                or self._dropped[signal] > self._reported[signal]
            ):
                self._failing[signal] = None
                self._report(signal, "delivering", None)
        return True

    def _fail(self, signal: str, code: str | None) -> None:
        if self._failing[signal] != code:
            self._failing[signal] = code
            self._report(signal, "failing", code)

    def _post(self, signal: str, batch: list[Frame]) -> Sent:
        body = encode(signal, batch, self._application)
        return self._sender.send(signal, body, len(batch), TIMEOUT_SECONDS)


def _rejected(signal: str, reply: bytes, sent: int) -> int:
    """How many frames an accepting collector says it refused (OTLP partial success)."""
    try:
        partial = json.loads(reply)["partialSuccess"][REJECTED[signal]]
        return min(sent, max(0, int(partial)))
    except (ValueError, KeyError, TypeError):
        return 0
