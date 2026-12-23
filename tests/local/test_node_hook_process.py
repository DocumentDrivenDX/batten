"""The Node process behind a TypeScript hook: admission, containment, bounds and failures."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path

import pytest
from _node_hooks import (
    ALEX,
    ARTIFACT,
    FIXTURES,
    KEY,
    UNGATED,
    Capture,
    build,
    digest,
    hook,
    needs_node,
)
from batten.capabilities import HostCapabilities
from batten.contracts import ExecutionScope, OperationCall, OperationOutcome
from batten.nodehook import NodeRun, node_hook
from batten.nodehook._node import NodeCommand, locate
from batten.nodehook._session import Progress, converse
from batten.nodehook._table import Table, refusal
from batten.nodehook._wire import PROTOCOL, Limits, Message, Oversize

CALL = OperationCall("a", {"x": 1}, ALEX, key=KEY)


class Live:
    def scope_active(self, scope):
        return True


def context():
    scope = ExecutionScope(ARTIFACT, ALEX, "req-1", 10**9, "lease")
    return HostCapabilities(Live(), Capture(), {}).context(scope)


class Inner:
    def __init__(self):
        self.calls = 0

    async def __call__(self, inputs: object = None) -> OperationOutcome:
        self.calls += 1
        return OperationOutcome("succeeded", "inner-invocation", {"inner": True})


def test_a_module_that_does_not_match_its_digest_is_refused_at_construction(
    tmp_path: Path,
) -> None:
    changed = tmp_path / "hook.mjs"
    changed.write_bytes((FIXTURES / "passthrough.mjs").read_bytes() + b"\n// changed\n")
    with pytest.raises(ValueError, match="sha256"):
        node_hook(changed, digest("passthrough"))
    with pytest.raises(ValueError, match="sha256"):
        node_hook(FIXTURES / "passthrough.mjs", "not-a-digest")


def test_a_missing_node_is_refused_at_construction(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Node"):
        node_hook(
            FIXTURES / "passthrough.mjs",
            digest("passthrough"),
            node=str(tmp_path / "no-node"),
        )


def _fake_node(tmp_path: Path, version: str) -> str:
    script = tmp_path / f"node-{version}"
    script.write_text(f"#!/bin/sh\necho v{version}\n")
    script.chmod(0o755)
    return str(script)


@pytest.mark.parametrize("version", ["20.18.0", "22.12.0", "22.22.0", "24.22.1"])
def test_a_node_that_does_not_deny_the_network_is_refused_by_default(
    tmp_path: Path, version: str
) -> None:
    with pytest.raises(ValueError, match="Node 25"):
        locate(_fake_node(tmp_path, version))


@pytest.mark.parametrize(
    ("version", "ok"),
    [
        ("20.18.0", False),
        ("22.12.0", False),
        ("22.13.0", True),
        ("22.22.0", True),
        ("24.22.1", True),
    ],
)
def test_the_opt_in_accepts_node_22_13_and_later_only(
    tmp_path: Path, version: str, ok: bool
) -> None:
    if ok:
        command = locate(_fake_node(tmp_path, version), allow_ungated_network=True)
        assert not command.gates_network
    else:
        with pytest.raises(ValueError, match="22.13"):
            locate(_fake_node(tmp_path, version), allow_ungated_network=True)


@pytest.mark.parametrize("version", ["25.0.0", "26.12.1"])
def test_a_network_gating_node_needs_no_opt_in(tmp_path: Path, version: str) -> None:
    command = locate(_fake_node(tmp_path, version))
    assert command.gates_network
    assert command.argv(Path("/h")) == [
        command.executable,
        "--permission",
        "--allow-fs-read=/h",
        "/h/runner.mjs",
    ]


def test_a_directory_path_with_a_comma_is_never_granted() -> None:
    with pytest.raises(ValueError, match="comma"):
        NodeCommand("node", (26, 0, 0)).argv(Path("/tmp/a,b"))


@needs_node
async def test_the_process_has_an_empty_environment_and_cannot_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BATTEN_HOOK_SENTINEL", "must-not-cross")
    runs: list[NodeRun] = []
    inner = Inner()
    result = await hook("sandbox", runs)(CALL, context(), inner)
    assert result.status == "succeeded", runs
    found = dict(result.result)
    # macOS adds __CF_USER_TEXT_ENCODING to every process; nothing comes from the host.
    assert set(found["env"]) <= {"__CF_USER_TEXT_ENCODING"}
    assert found["write"] == "ERR_ACCESS_DENIED"
    assert found["readOutside"] == "ERR_ACCESS_DENIED"
    assert found["child"] == "ERR_ACCESS_DENIED"
    assert Path(str(found["cwd"])).name.startswith("batten-hook-")
    assert not Path(str(found["cwd"])).exists()
    assert "console output" in runs[0].stderr
    assert inner.calls == 0


@needs_node
async def test_a_crash_after_proceed_is_uncertain_with_the_proceed_invocation() -> None:
    inner = Inner()
    result = await hook("crash_after")(CALL, context(), inner)
    assert result == OperationOutcome(
        "uncertain", "inner-invocation", {}, "hook_failed"
    )
    assert inner.calls == 1


@needs_node
async def test_a_crash_before_proceed_is_unavailable_under_the_call_key() -> None:
    inner = Inner()
    result = await hook("crash_before")(CALL, context(), inner)
    assert result == OperationOutcome("unavailable", KEY, {}, "hook_failed")
    assert inner.calls == 0


@needs_node
async def test_an_invalid_outcome_follows_the_failure_rules() -> None:
    runs: list[NodeRun] = []
    result = await hook("invalid_outcome", runs)(CALL, context(), Inner())
    assert (result.status, result.code) == ("unavailable", "hook_failed")
    assert runs[0].failure == "invalid_outcome"


@needs_node
async def test_a_message_over_the_bound_ends_the_hook() -> None:
    runs: list[NodeRun] = []
    limited = hook("oversize", runs, max_message_bytes=65536)
    result = await limited(CALL, context(), Inner())
    assert (result.status, result.code) == ("unavailable", "hook_failed")
    assert runs[0].failure == "message_limit"


@needs_node
async def test_a_call_too_large_to_start_the_hook_is_invalid_and_runs_nothing() -> None:
    runs: list[NodeRun] = []
    inner = Inner()
    large = OperationCall("a", {"x": "y" * 8192}, ALEX, key=KEY)
    result = await hook("passthrough", runs, max_message_bytes=4096)(
        large, context(), inner
    )
    assert result == OperationOutcome("invalid", KEY, {}, "inputs_too_large")
    assert inner.calls == 0
    assert runs[0].failure == "inputs_too_large" and runs[0].pid is None


@needs_node
async def test_messages_past_the_count_bound_end_the_hook() -> None:
    runs: list[NodeRun] = []
    inner = Inner()
    result = await hook("passthrough", runs, max_messages=1)(CALL, context(), inner)
    assert result == OperationOutcome(
        "uncertain", "inner-invocation", {}, "hook_failed"
    )
    assert runs[0].failure == "count_limit" and inner.calls == 1


@needs_node
async def test_stderr_is_kept_as_a_bounded_excerpt_outside_the_outcome() -> None:
    runs: list[NodeRun] = []
    noisy = hook("noisy", runs, max_stderr_bytes=1000)
    result = await noisy(CALL, context(), Inner())
    assert result == OperationOutcome("succeeded", KEY, {"ok": True}, None)
    assert len(runs[0].stderr) == 1000 and runs[0].stderr_truncated


@needs_node
async def test_unbound_capabilities_refuse_with_the_codes_a_python_hook_sees() -> None:
    result = await hook("refused")(CALL, context(), Inner())
    assert result.result == {
        "storage": "denied",
        "egress": "unknown_connection",
        "jobs": "capability_unavailable",
        "badArguments": "invalid_request",
    }


@needs_node
async def test_deeply_nested_json_after_proceed_is_uncertain_not_a_raise() -> None:
    runs: list[NodeRun] = []
    inner = Inner()
    result = await hook("deep_json", runs)(CALL, context(), inner)
    assert (result.status, result.code) == ("uncertain", "hook_failed")
    assert runs[0].failure == "malformed" and inner.calls == 1


@needs_node
async def test_an_unexpected_error_after_proceed_is_uncertain_with_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(context: object, args: object) -> object:
        raise ValueError("a capability bug")

    monkeypatch.setattr("batten.nodehook._storage.write", broken)
    runs: list[NodeRun] = []
    inner = Inner()
    result = await hook("storage_after", runs)(CALL, context(), inner)
    assert (result.status, result.code) == ("uncertain", "hook_failed")
    assert runs[0].failure == "internal:ValueError" and inner.calls == 1


@needs_node
async def test_an_unexpected_error_before_proceed_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(context: object, args: object) -> object:
        raise TypeError("a capability bug")

    monkeypatch.setattr("batten.nodehook._storage.write", broken)
    result = await hook("oversize")(CALL, context(), Inner())
    assert (result.status, result.code) == ("unavailable", "hook_failed")


@needs_node
async def test_an_observer_that_raises_does_not_replace_the_outcome() -> None:
    def observer(run: NodeRun) -> None:
        raise RuntimeError("observer bug")

    inner = Inner()
    node = node_hook(
        FIXTURES / "passthrough.mjs",
        digest("passthrough"),
        observe=observer,
        allow_ungated_network=UNGATED,
    )
    result = await node(CALL, context(), inner)
    assert result.status == "succeeded"


@needs_node
async def test_a_second_cancellation_during_close_still_reports_the_run() -> None:
    runs: list[NodeRun] = []
    task = asyncio.ensure_future(hook("hang", runs)(CALL, context(), Inner()))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runs and runs[0].failure == "cancelled"


class _Fake:
    def __init__(self, messages: list[Message]) -> None:
        self.messages, self.sent = messages, []

    async def send(self, message: Mapping[str, object]) -> None:
        if message.get("type") == "result" and message.get("ok") is True:
            raise Oversize()
        self.sent.append(message)

    async def receive(self) -> Message:
        return self.messages.pop(0)


async def test_a_reply_too_large_after_the_effect_is_not_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handle(self: object, message: object) -> tuple[int, dict[str, object]]:
        return 7, {"type": "result", "id": 7, "ok": True, "value": "x" * 10}

    monkeypatch.setattr(Table, "handle", handle)
    done: Message = {
        "protocol": PROTOCOL,
        "type": "done",
        "outcome": {"status": "succeeded"},
    }
    fake = _Fake([{"protocol": PROTOCOL, "type": "capability"}, done])
    result = await converse(fake, CALL, context(), Inner(), Progress(), Limits())
    assert result.status == "succeeded"
    assert fake.sent[-1] == refusal(7, "response_too_large")


@needs_node
async def test_concurrent_large_capability_calls_do_not_deadlock(
    tmp_path: Path,
) -> None:
    built = await build(tmp_path, {"a": hook("concurrent")}, timeout=20.0)
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY, scope=scope))
    assert result.status == "succeeded", result
    assert result.result["sizes"] == [40000] * 24
    await built.aclose()
