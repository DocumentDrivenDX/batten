import pytest
from batten.capabilities.compose import CapabilityBindings, LateGate, compose
from batten.contracts import (
    Actor,
    ArtifactRef,
    ExecutionScope,
    OperationCall,
    OperationOutcome,
)


class Capture:
    async def capture(self, actor, operation, invocation, status, mutation):
        return None


class Execution:
    async def prepare(self):
        return None

    async def invoke(self, call):
        return OperationOutcome("succeeded", call.key or "", {})

    async def aclose(self):
        return None


class Host:
    def scope_active(self, scope):
        return True


def scope() -> ExecutionScope:
    return ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "r", 10**9, "l")


def test_the_gate_reports_no_active_scope_until_it_is_bound():
    gate = LateGate()
    assert not gate.scope_active(scope())
    gate.bind(Host())
    assert gate.scope_active(scope())


async def hook(call: OperationCall, context, proceed):
    return await proceed()


def test_compose_wraps_only_when_there_are_hooks_and_checks_their_names():
    base = Execution()
    plain = compose(LateGate(), Capture(), {}, CapabilityBindings(), base, {}, ["go"])
    assert plain.execution is base
    hooked = compose(
        LateGate(), Capture(), {}, CapabilityBindings(), base, {"go": hook}, ["go"]
    )
    assert hooked.execution is not base
    with pytest.raises(ValueError, match="hook names an operation"):
        compose(
            LateGate(), Capture(), {}, CapabilityBindings(), base, {"no": hook}, ["go"]
        )
