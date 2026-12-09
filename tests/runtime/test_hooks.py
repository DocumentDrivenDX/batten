from contextlib import asynccontextmanager

from batten.capabilities import HostCapabilities, SecretsBinding, with_hooks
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
ALEX = Actor("alex")


class Allow:
    async def check(self, actor, operation):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    @asynccontextmanager
    async def scope(self, actor, operation, invocation):
        yield

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status))


class Echo:
    def __init__(self):
        self.calls = 0

    async def prepare(self):
        return None

    async def invoke(self, call):
        self.calls += 1
        return OperationOutcome("succeeded", "x", {"inner": call.operation})

    async def aclose(self):
        return None


class Source:
    async def read(self, key):
        return "fabricated-hook-secret"


class Gate:
    def __init__(self):
        self.host = None

    def scope_active(self, scope):
        return self.host is not None and self.host.scope_active(scope)


async def build(hooks):
    capture, echo, gate = Capture(), Echo(), Gate()
    caps = HostCapabilities(
        gate,
        capture,
        {"secrets": [{"purpose": "crm-api", "description": "t"}]},
        secrets=SecretsBinding({"crm-api": "k"}, Source()),
    )
    host = create_host(
        HostConfig(ARTIFACT, (Operation("a", False), Operation("b", False)), 2, 5.0),
        HostServices(Allow(), capture, with_hooks(echo, hooks, caps), "owned"),
    )
    gate.host = host
    await host.start()
    await host.admit(ARTIFACT)
    return host, capture, echo


async def test_hook_runs_with_a_scope_bound_context_and_can_proceed():
    async def hook(call, context, proceed):
        secret = await context.secrets().resolve("crm-api")
        inner = await proceed()
        return OperationOutcome(
            "succeeded", inner.invocation, {"len": len(secret.reveal()), **inner.result}
        )

    host, capture, echo = await build({"a": hook})
    scope = await host.open_scope(ALEX, "req-1")
    result = await host.invoke(OperationCall("a", {}, ALEX, scope=scope))
    assert result.status == "succeeded"
    assert result.result == {"len": 22, "inner": "a"}
    assert ("secret:crm-api", "resolved") in capture.frames
    assert "fabricated-hook-secret" not in repr(capture.frames)
    passthrough = await host.invoke(OperationCall("b", {}, ALEX, scope=scope))
    assert passthrough.result == {"inner": "b"} and echo.calls == 2
    await host.aclose()


async def test_hook_without_a_scope_is_denied_and_never_runs():
    ran = []

    async def hook(call, context, proceed):
        ran.append(1)
        return await proceed()

    host, _, echo = await build({"a": hook})
    result = await host.invoke(OperationCall("a", {}, ALEX))
    assert (result.status, result.code) == ("denied", "no_scope")
    assert ran == [] and echo.calls == 0
    await host.aclose()


async def test_invoke_scoped_opens_a_scope_for_the_call_and_closes_it():
    async def hook(call, context, proceed):
        secret = await context.secrets().resolve("crm-api")
        inner = await proceed()
        return OperationOutcome(
            "succeeded", inner.invocation, {"len": len(secret.reveal()), **inner.result}
        )

    host, capture, echo = await build({"a": hook})
    result = await host.invoke_scoped(OperationCall("a", {}, ALEX))
    assert result.status == "succeeded" and result.result == {"len": 22, "inner": "a"}
    assert ("secret:crm-api", "resolved") in capture.frames
    assert host._scopes == {}  # closed after the call
    passthrough = await host.invoke_scoped(OperationCall("b", {}, ALEX))
    assert passthrough.result == {"inner": "b"} and echo.calls == 2
    await host.aclose()


async def test_invoke_scoped_refuses_when_no_scope_can_be_opened():
    host, capture, echo = await build({"a": lambda call, context, proceed: proceed()})
    held = [await host.open_scope(ALEX, f"req-{n}") for n in range(2)]  # the limit is 2
    busy = await host.invoke_scoped(OperationCall("a", {}, ALEX))
    assert (busy.status, busy.code) == ("unavailable", "limit_exceeded")
    assert echo.calls == 0 and ("a", "unavailable") in capture.frames
    for scope in held:
        await host.close_scope(scope)
    await host.aclose()
    closed = await host.invoke_scoped(OperationCall("a", {}, ALEX))
    assert (closed.status, closed.code) == ("denied", "not_admitted")


class Inputs(Echo):
    async def invoke(self, call):
        self.calls += 1
        return OperationOutcome(
            "succeeded", call.key or "x", {"inputs": dict(call.inputs)}
        )


async def build_inputs(hooks):
    capture, inner, gate = Capture(), Inputs(), Gate()
    caps = HostCapabilities(gate, capture, {})
    host = create_host(
        HostConfig(ARTIFACT, (Operation("a", True),), 2, 5.0),
        HostServices(Allow(), capture, with_hooks(inner, hooks, caps), "owned"),
    )
    gate.host = host
    await host.start()
    await host.admit(ARTIFACT)
    return host, inner


async def test_hook_may_proceed_with_inputs_it_worked_out():
    async def hook(call, context, proceed):
        return await proceed({**call.inputs, "stored_at": "objects/v2"})

    host, inner = await build_inputs({"a": hook})
    key = "0123456789abcdef0123456789abcdef"
    scope = await host.open_scope(ALEX, "req-1")
    result = await host.invoke(
        OperationCall("a", {"name": "n"}, ALEX, key, scope=scope)
    )
    assert result.status == "succeeded" and result.invocation == key
    assert result.result == {"inputs": {"name": "n", "stored_at": "objects/v2"}}
    await host.aclose()


async def test_inputs_a_hook_proceeds_with_must_be_transport_data():
    async def hook(call, context, proceed):
        return await proceed({"when": object()})

    host, inner = await build_inputs({"a": hook})
    scope = await host.open_scope(ALEX, "req-1")
    result = await host.invoke(OperationCall("a", {}, ALEX, scope=scope))
    assert (result.status, result.code) == ("invalid", "invalid") and inner.calls == 0
    await host.aclose()
