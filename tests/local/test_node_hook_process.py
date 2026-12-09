"""The Node process behind a TypeScript hook: admission, containment, bounds and failures."""

from __future__ import annotations

from pathlib import Path

import pytest
from _node_hooks import ALEX, ARTIFACT, FIXTURES, KEY, Capture, digest, hook, needs_node
from batten.capabilities import HostCapabilities
from batten.contracts import ExecutionScope, OperationCall, OperationOutcome
from batten.nodehook import NodeRun, node_hook
from batten.nodehook._node import NodeCommand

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

    async def __call__(self) -> OperationOutcome:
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


@pytest.mark.parametrize(
    ("version", "flag", "grant"),
    [
        ((20, 18, 0), "--experimental-permission", "/h/*"),
        ((22, 12, 0), "--experimental-permission", "/h/*"),
        ((22, 13, 0), "--permission", "/h"),
        ((22, 22, 0), "--permission", "/h"),
        ((23, 4, 0), "--experimental-permission", "/h/*"),
        ((23, 5, 0), "--permission", "/h"),
        ((24, 0, 0), "--permission", "/h"),
    ],
)
def test_the_permission_flag_follows_the_node_version(
    version: tuple[int, int, int], flag: str, grant: str
) -> None:
    argv = NodeCommand("node", version).argv(Path("/h"))
    assert argv == ["node", flag, f"--allow-fs-read={grant}", "/h/runner.mjs"]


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
