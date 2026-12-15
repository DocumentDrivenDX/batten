"""The call's own span on requests to other services, and a release's attribute slots
(CONTRACT-001)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    OperationCall,
    OperationOutcome,
    correlated,
    outgoing_traceparent,
)
from batten.hosting.local._bundle_capabilities import BundleCapabilities
from batten.hosting.local.artifacts import (
    LocalObservations,
    prepare_release,
    release_operations,
)
from batten.model import Message, Request
from batten.model.https import ChatCompletionsBackend
from batten.network.egress import (
    Caps,
    ConnectionSpec,
    RawResponse,
    create_egress,
)
from batten.runtime import create_host
from test_bundle_hooks import release

TRACE, CALLER = "ab" * 16, "cd" * 8
REPLY = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
AUDIT = {"audit": {"save": {"engagement": "engagement_id"}}}


class Wire:
    """Keeps the headers of every request and answers each the same way."""

    def __init__(self) -> None:
        self.sent: list[Mapping[str, str]] = []

    async def send(self, *, headers: Mapping[str, str], **_: Any) -> RawResponse:
        self.sent.append(headers)
        return RawResponse(200, {}, REPLY)


class People:
    async def check(self, actor: Actor, operation: str) -> bool:
        return True


class Calling:
    """An operation that calls a connection twice and a model once."""

    def __init__(self, wire: Wire) -> None:
        spec = ConnectionSpec("crm", "api.example.com", frozenset({"GET"}))
        caps = Caps(approved_hosts=frozenset({"api.example.com"}))
        self.connection = create_egress([spec], wire, caps).connection("crm")
        self.model = ChatCompletionsBackend(wire, "ai.example.com", self.key)

    async def key(self) -> str:
        return "fabricated"

    async def prepare(self) -> None: ...
    async def aclose(self) -> None: ...

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        await self.connection.request("GET", "/a")
        await self.connection.request("GET", "/b", headers={"Traceparent": "own"})
        await self.model.complete(Request("m", (Message("user", "hi"),), 8, None))
        return OperationOutcome("succeeded", "", {})


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


async def test_egress_and_model_calls_carry_the_operations_span(tmp_path: Path) -> None:
    wire, log = Wire(), LocalObservations(tmp_path, "app", timeout_ms=1000)
    artifact = ArtifactRef("app", "d" * 64)
    operations = release_operations(
        ["save"], {"save": (("engagement", "engagement_id"),)}
    )
    host = create_host(
        HostConfig(artifact, operations, 4, 5.0),
        HostServices(People(), log, Calling(wire), "owned"),
    )
    async with host:
        await host.admit(artifact)
        with correlated([f"00-{TRACE}-{CALLER}-00"]):
            outcome = await host.invoke(
                OperationCall("save", {"engagement_id": "E-1"}, Actor("alex"), "0" * 32)
            )
    await log.aclose()
    assert outcome.status == "succeeded"
    (span,) = lines(tmp_path / "spans.jsonl")
    own = f"00-{TRACE}-{span['span_id']}-01"
    first, second, model = wire.sent
    assert first["traceparent"] == model["traceparent"] == own
    # An application that sends its own header keeps it, and only one is sent.
    assert [v for k, v in second.items() if k.lower() == "traceparent"] == ["own"]
    for frame in lines(tmp_path / "audit.jsonl"):
        assert frame["attributes"] == {"engagement": "E-1"}


async def test_nothing_is_sent_outside_a_call() -> None:
    wire = Wire()
    with correlated([f"00-{TRACE}-{CALLER}-00"]):  # the caller's span is not ours
        assert outgoing_traceparent() is None
        await Calling(wire).connection.request("GET", "/a")
    assert "traceparent" not in wire.sent[0]


def test_a_release_declares_its_slots_for_every_host() -> None:
    raw = json.dumps(AUDIT).encode()
    assert prepare_release(release({"capabilities.json": raw}))[5] == {
        "save": (("engagement", "engagement_id"),)
    }
    read = BundleCapabilities.read({"capabilities.json": raw}, {})
    assert (read.settings, dict(read.slots)) == (
        {},
        {"save": (("engagement", "engagement_id"),)},
    )


@pytest.mark.parametrize("declared", [[], {"save": []}, {"save": {"Bad": "x"}}])
def test_invalid_slots_refuse_the_release(declared: object) -> None:
    raw = json.dumps({"audit": declared}).encode()
    with pytest.raises(ValueError, match="invalid audit attributes"):
        prepare_release(release({"capabilities.json": raw}))


def test_slots_for_an_undeclared_action_refuse_the_release() -> None:
    with pytest.raises(ValueError, match="does not declare: other"):
        release_operations(["save"], {"other": (("a", "b"),)})
