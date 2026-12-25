from contextlib import asynccontextmanager
from typing import Any

from batten.capabilities import HostCapabilities, with_hooks
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.runtime import create_host

ARTIFACT = ArtifactRef("app", "digest")
ANA = Actor("ana")
JOB = Actor("application", kind="batch")
ROBOT = Actor("robot", kind="service")
IDS = {"ana": "workspace-user:11", "application": "workspace-user:99", "robot": "x"}


class Allow:
    async def check(self, actor, operation):
        return True


class Permanent(Allow):
    def permanent_id(self, actor):
        return IDS.get(actor.subject)


class Capture:
    @asynccontextmanager
    async def scope(self, actor, operation, invocation):
        yield

    async def capture(self, actor, operation, invocation, status, mutation):
        return None


class Record:
    def __init__(self):
        self.seen = []

    async def prepare(self):
        return None

    async def invoke(self, call):
        self.seen.append(call.person_id)
        return OperationOutcome("succeeded", "x", {})

    async def aclose(self):
        return None


class Gate:
    host: Any = None

    def scope_active(self, scope):
        return self.host.scope_active(scope)


async def build(identity, hooks=None):
    capture, record, gate = Capture(), Record(), Gate()
    caps = HostCapabilities(gate, capture, {})
    host = create_host(
        HostConfig(ARTIFACT, (Operation("a", False),), 2, 5.0),
        HostServices(identity, capture, with_hooks(record, hooks or {}, caps), "owned"),
    )
    gate.host = host
    await host.start()
    await host.admit(ARTIFACT)
    return host, record


async def test_a_person_call_carries_the_hosts_permanent_id():
    host, record = await build(Permanent())
    await host.invoke(OperationCall("a", {}, ANA))
    await host.invoke_scoped(OperationCall("a", {}, ANA))
    assert record.seen == ["workspace-user:11"] * 2
    await host.aclose()


async def test_a_value_the_caller_passed_is_overwritten():
    host, record = await build(Permanent())
    await host.invoke(OperationCall("a", {}, ANA, person_id="workspace-user:7"))
    await host.invoke_scoped(OperationCall("a", {}, ANA, person_id="workspace-user:7"))
    await host.invoke(
        OperationCall("a", {}, Actor("ben"), person_id="workspace-user:7")
    )
    assert record.seen == ["workspace-user:11", "workspace-user:11", None]
    await host.aclose()


async def test_batch_and_service_actors_have_none():
    host, record = await build(Permanent())
    await host.invoke(OperationCall("a", {}, JOB, person_id="workspace-user:7"))
    await host.invoke(OperationCall("a", {}, ROBOT))
    assert record.seen == [None, None]
    await host.aclose()


async def test_an_identity_without_permanent_ids_gives_none():
    host, record = await build(Allow())
    await host.invoke(OperationCall("a", {}, ANA, person_id="workspace-user:7"))
    assert record.seen == [None]
    await host.aclose()


async def test_a_hook_sees_it_and_what_it_proceeds_with_keeps_it():
    seen = []

    async def hook(call, context, proceed):
        seen.append(call.person_id)
        return await proceed({"n": 1})

    host, record = await build(Permanent(), {"a": hook})
    scope = await host.open_scope(ANA, "req-1")
    await host.invoke(OperationCall("a", {}, ANA, scope=scope, person_id="forged"))
    assert seen == ["workspace-user:11"] and record.seen == ["workspace-user:11"]
    assert replace(OperationCall("a", {}, ANA), person_id="p").person_id == "p"
    await host.aclose()
