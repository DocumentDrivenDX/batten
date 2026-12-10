"""TypeScript hooks through a real host: the Python hook tests ported to `node_hook`."""

from __future__ import annotations

from pathlib import Path

from _node_hooks import ALEX, KEY, build, hook, needs_node
from batten.contracts import OperationCall
from batten.nodehook import NodeRun

pytestmark = needs_node


async def test_a_node_hook_uses_storage_egress_and_jobs_through_its_scope(
    tmp_path: Path,
) -> None:
    runs: list[NodeRun] = []
    built = await build(tmp_path, {"a": hook("capabilities", runs)})
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(
        OperationCall("a", {"x": 1}, ALEX, key=KEY, scope=scope)
    )
    assert result.status == "succeeded", runs
    assert result.result == {
        "inner": "a",
        "stored": "hello alex",
        "keys": ["note.txt"],
        "crm": {"found": 1},
        "refused": "unknown_connection",
        "status": "queued",
        "runs": 1,
        "size": 10,
        "removed": "deleted",
        "cancelled": "cancelled",
    }
    operations = [operation for operation, _ in built.capture.frames]
    for frame in (
        "storage:write:attachments",
        "storage:read:attachments",
        "storage:list:attachments",
        "storage:stat:attachments",
        "storage:delete:attachments",
        "egress:crm",
        "jobs:start:import",
        "jobs:read:import",
        "jobs:cancel:import",
    ):
        assert frame in operations
    assert built.transport.sent == [("api.example.com", "GET", "/people?q=ada")]
    assert built.echo.calls == 1
    assert runs[0].failure is None and runs[0].exit_code is not None
    passthrough = await built.host.invoke(OperationCall("b", {}, ALEX, scope=scope))
    assert passthrough.result == {"inner": "b"} and built.echo.calls == 2
    await built.aclose()


async def test_a_node_hook_without_a_scope_is_denied_and_node_never_starts(
    tmp_path: Path,
) -> None:
    runs: list[NodeRun] = []
    built = await build(tmp_path, {"a": hook("passthrough", runs)})
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY))
    assert (result.status, result.code) == ("denied", "no_scope")
    assert runs == [] and built.echo.calls == 0
    await built.aclose()


async def test_proceed_runs_once_and_a_second_proceed_is_refused(
    tmp_path: Path,
) -> None:
    runs: list[NodeRun] = []
    built = await build(tmp_path, {"a": hook("proceed_twice", runs)})
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY, scope=scope))
    assert (result.status, result.code) == ("uncertain", "hook_failed")
    assert built.echo.calls == 1
    assert runs[0].failure == "second_proceed"
    await built.aclose()


async def test_a_capability_outside_the_table_ends_the_hook_before_proceed(
    tmp_path: Path,
) -> None:
    runs: list[NodeRun] = []
    built = await build(tmp_path, {"a": hook("unknown_capability", runs)})
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY, scope=scope))
    assert (result.status, result.code) == ("unavailable", "hook_failed")
    assert built.echo.calls == 0
    assert runs[0].failure == "unknown_capability"
    assert not any(op.startswith("secret") for op, _ in built.capture.frames)
    await built.aclose()


async def test_the_host_timeout_kills_the_node_process(tmp_path: Path) -> None:
    runs: list[NodeRun] = []
    built = await build(tmp_path, {"a": hook("hang", runs)}, timeout=1.0)
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY, scope=scope))
    assert (result.status, result.code) == ("uncertain", "timeout")
    (run,) = runs
    assert run.failure == "cancelled"
    assert run.exit_code == -9
    assert built.echo.calls == 0
    await built.aclose()


async def test_a_crash_before_proceed_is_unavailable_and_runs_nothing(
    tmp_path: Path,
) -> None:
    runs: list[NodeRun] = []
    built = await build(tmp_path, {"a": hook("crash_before", runs)})
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY, scope=scope))
    assert (result.status, result.code) == ("unavailable", "hook_failed")
    assert built.echo.calls == 0
    assert runs[0].failure == "exited" and runs[0].exit_code == 1
    assert "failed before proceed" in runs[0].stderr
    assert "failed before proceed" not in repr(result)
    await built.aclose()


async def test_a_crash_after_proceed_is_uncertain(tmp_path: Path) -> None:
    runs: list[NodeRun] = []
    built = await build(tmp_path, {"a": hook("crash_after", runs)})
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY, scope=scope))
    assert (result.status, result.code) == ("uncertain", "hook_failed")
    assert built.echo.calls == 1
    await built.aclose()


async def test_a_node_hook_may_proceed_with_inputs_it_worked_out(
    tmp_path: Path,
) -> None:
    built = await build(tmp_path, {"a": hook("proceed_inputs", [])})
    scope = await built.host.open_scope(ALEX, "req-1")
    call = OperationCall("a", {"name": "n"}, ALEX, key=KEY, scope=scope)
    result = await built.host.invoke(call)
    assert result.status == "succeeded"
    assert built.echo.inputs == [{"name": "n", "stored_at": "objects/v2"}]
    await built.aclose()


async def test_proceed_inputs_that_are_not_an_object_end_the_hook(
    tmp_path: Path,
) -> None:
    built = await build(tmp_path, {"a": hook("proceed_bad_inputs", [])})
    scope = await built.host.open_scope(ALEX, "req-1")
    result = await built.host.invoke(OperationCall("a", {}, ALEX, key=KEY, scope=scope))
    assert (result.status, result.code) == ("unavailable", "hook_failed")
    assert built.echo.calls == 0
    await built.aclose()
