import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.capabilities import (
    ExecutablesBindingConfig,
    HostCapabilities,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.executables import (
    Asset,
    Concurrency,
    ExecutableError,
    Finished,
    Job,
    Limits,
    ToolBinding,
    admit,
    create_executables,
    parse_declaration,
)
from batten.permissions import Approver, Ledger, Policy
from batten.permissions.sqlite import SqliteEventStore

SHA = "a" * 64
ASSET_SHA = "b" * 64


class Runner:
    """A fake runner that records jobs and answers with a fixed report."""

    def __init__(self, *, denied=True, report=None, delay=0.0, error=None):
        self.network_denied = denied
        self.jobs: list[Job] = []
        self.killed: list[str] = []
        self.report = report or Finished(0, b"{}", b"", False, (("out.txt", b"x"),))
        self.delay, self.error = delay, error

    async def run(self, job):
        self.jobs.append(job)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.report

    async def kill(self, job_id):
        self.killed.append(job_id)


def binding(runner, **changes):
    base = ToolBinding(
        runner,
        "/opt/tools/bun",
        SHA,
        "operator",
        ("{tool}/stemma.js", "check"),
        {"stemma.js": Asset("/opt/tools/stemma.js", ASSET_SHA)},
    )
    return replace(base, **changes)


DECLARED = {"tools": [{"id": "stemma", "args": ["{tool}/stemma.js", "check"]}]}


def test_the_declaration_is_strict():
    assert parse_declaration(DECLARED).tools[0].args == ("{tool}/stemma.js", "check")
    for bad in (
        {},
        {"tools": []},
        {"tools": [{"id": "Stemma"}]},
        {"tools": [{"id": "a"}, {"id": "a"}]},
        {"tools": [{"id": "a", "path": "/bin/sh"}]},
        {"tools": [{"id": "a", "args": "check"}]},
        {"tools": [{"id": "a", "args": ["x\x00"]}]},
        {"tools": [{"id": "a", "args": ["{tool}/../etc"]}]},
        {"tools": [{"id": "a", "timeout_ms": 0}]},
        {"tools": [{"id": "a"}], "network": "any"},
    ):
        with pytest.raises(ExecutableError) as refused:
            parse_declaration(bad)
        assert refused.value.code == "invalid_request"


def test_admission_needs_a_pinned_approval_and_a_runner_off_the_network():
    declaration = parse_declaration(DECLARED)
    admit(declaration, {"stemma": binding(Runner())})
    for bad in (
        {},
        {"stemma": binding(Runner(), sha256="A" * 64)},
        {"stemma": binding(Runner(), executable="bun")},
        {"stemma": binding(Runner(), executable="/opt/../bin/sh")},
        {"stemma": binding(Runner(), approved_by="")},
        {"stemma": binding(Runner(), assets={})},
        {"stemma": binding(Runner(), assets={"stemma.js": Asset("rel", ASSET_SHA)})},
        {"stemma": binding(Runner(denied=False))},
        {"stemma": binding(Runner(), args=())},
        {"stemma": binding(Runner(), args=("{tool}/stemma.js",))},
        {"stemma": binding(Runner(), args=("{tool}/stemma.js", "check", "-e"))},
    ):
        with pytest.raises(ExecutableError) as refused:
            admit(declaration, bad)
        assert refused.value.code == "unknown_tool"
    admit(declaration, {"stemma": binding(Runner(denied=False), unisolated=True)})


async def test_a_run_passes_the_pins_prefix_files_and_lowered_timeout():
    runner = Runner()
    declared = {"tools": [{**DECLARED["tools"][0], "timeout_ms": 5000}]}
    executables = create_executables(
        parse_declaration(declared), {"stemma": binding(runner)}, Concurrency()
    )
    ran = await executables.tool("stemma").run(
        ["--format", "json"], files={"p/a.md": b"a"}, stdin=b"in"
    )
    assert ran.exit_code == 0 and ran.files == {"out.txt": b"x"}
    job = runner.jobs[0]
    assert job.executable == "/opt/tools/bun" and job.sha256 == SHA
    assert job.prefix == ("{tool}/stemma.js", "check")
    assert job.args == ("--format", "json")
    assert job.files == (("p/a.md", b"a"),) and job.stdin == b"in"
    assert job.wall_clock_ms == 5000 and job.network is False
    assert dict(job.assets)["stemma.js"].sha256 == ASSET_SHA


@pytest.mark.parametrize(
    "files",
    [
        {"/etc/passwd": b""},
        {"../x": b""},
        {"a/./b": b""},
        {"a//b": b""},
        {"a\\b": b""},
        {"a": b"", "a/b": b""},
        {"a": "text"},
    ],
)
async def test_input_paths_stay_inside_the_directory(files):
    runner = Runner()
    executables = create_executables(
        parse_declaration(DECLARED), {"stemma": binding(runner)}, Concurrency()
    )
    with pytest.raises(ExecutableError) as refused:
        await executables.tool("stemma").run(files=files)
    assert refused.value.code == "invalid_request" and runner.jobs == []


async def test_inputs_and_arguments_are_bounded():
    runner = Runner()
    limits = Limits(input_files=1, input_bytes=4)
    executables = create_executables(
        parse_declaration(DECLARED),
        {"stemma": binding(runner, limits=limits)},
        Concurrency(),
    )
    tool = executables.tool("stemma")
    for call in (
        tool.run(files={"a": b"", "b": b""}),
        tool.run(files={"a": b"12345"}),
        tool.run(stdin=b"12345"),
        tool.run(["x"] * 300),
        tool.run(["x" * 5000]),
    ):
        with pytest.raises(ExecutableError) as refused:
            await call
        assert refused.value.code == "invalid_request"
    assert runner.jobs == []


async def test_a_timeout_kills_the_job_and_is_a_run_limit():
    runner = Runner(delay=5)
    declared = {"tools": [{**DECLARED["tools"][0], "timeout_ms": 20}]}
    executables = create_executables(
        parse_declaration(declared), {"stemma": binding(runner)}, Concurrency()
    )
    with pytest.raises(ExecutableError) as limit:
        await executables.tool("stemma").run()
    assert limit.value.code == "run_limit"
    assert runner.killed == [runner.jobs[0].id]


@pytest.mark.parametrize(
    ("report", "code"),
    [
        (Finished(0, b"x" * 9, b"", False), "run_limit"),
        (Finished(0, b"", b"", False, (("a", b""), ("b", b""))), "run_limit"),
        (Finished(0, b"", b"", False, (("a", b"x" * 9),)), "run_limit"),
        (Finished(0, b"", b"", False, (("../a", b""),)), "unavailable"),
        (Finished(0, b"", b"", False, (), (), ("/abs",)), "unavailable"),
    ],
)
async def test_the_client_holds_the_report_to_the_ceilings(report, code):
    limits = Limits(stdout_bytes=8, output_files=1, output_bytes=8)
    executables = create_executables(
        parse_declaration(DECLARED),
        {"stemma": binding(Runner(report=report), limits=limits)},
        Concurrency(),
    )
    with pytest.raises(ExecutableError) as refused:
        await executables.tool("stemma").run()
    assert refused.value.code == code


async def test_stderr_is_kept_to_its_ceiling_and_a_nonzero_exit_is_a_result():
    report = Finished(4, b"", b"e" * 10, False)
    executables = create_executables(
        parse_declaration(DECLARED),
        {"stemma": binding(Runner(report=report), limits=Limits(stderr_bytes=3))},
        Concurrency(),
    )
    ran = await executables.tool("stemma").run()
    assert (ran.exit_code, ran.stderr, ran.stderr_truncated) == (4, b"eee", True)


async def test_a_runner_failure_is_unavailable_and_its_own_refusal_passes_through():
    for error, code in (
        (OSError("boom"), "unavailable"),
        (ExecutableError("unavailable", "pin"), "unavailable"),
        (ExecutableError("run_limit", "stdout"), "run_limit"),
    ):
        executables = create_executables(
            parse_declaration(DECLARED),
            {"stemma": binding(Runner(error=error))},
            Concurrency(),
        )
        with pytest.raises(ExecutableError) as refused:
            await executables.tool("stemma").run()
        assert refused.value.code == code and refused.value.detail != "boom"


async def test_concurrency_is_per_tool_and_shared():
    shared = Concurrency()
    runner = Runner(delay=0.05)
    limits = Limits(concurrency=1)
    executables = create_executables(
        parse_declaration(DECLARED), {"stemma": binding(runner, limits=limits)}, shared
    )
    first = asyncio.ensure_future(executables.tool("stemma").run())
    await asyncio.sleep(0)
    with pytest.raises(ExecutableError) as busy:
        await executables.tool("stemma").run()
    assert busy.value.code == "backpressure"
    await first
    await executables.tool("stemma").run()


def test_an_undeclared_tool_is_unknown():
    executables = create_executables(
        parse_declaration(DECLARED), {"stemma": binding(Runner())}, Concurrency()
    )
    with pytest.raises(ExecutableError) as unknown:
        executables.tool("other")
    assert unknown.value.code == "unknown_tool"


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status))


def scope():
    return ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")


SETTINGS = {"executables": DECLARED}


async def test_the_host_refuses_an_unbound_tool_and_audits_a_bound_one_without_detail():
    with pytest.raises(ExecutableError) as unbound:
        HostCapabilities(Gate(), Capture(), SETTINGS)
    assert unbound.value.code == "unknown_tool"
    capture = Capture()
    config = ExecutablesBindingConfig({"stemma": binding(Runner())})
    caps = HostCapabilities(Gate(), capture, SETTINGS, executables=config)
    tool = caps.context(scope()).executables().tool("stemma")
    await tool.run(["secret-argument"], files={"private-name.md": b"secret-content"})
    operations = {op for op, _ in capture.frames}
    assert operations == {"executables:run:stemma"}
    statuses = " ".join(status for _, status in capture.frames)
    assert "secret" not in statuses and "private-name" not in statuses
    assert "exit=0" in statuses and "by=operator" in statuses
    assert f"sha256={SHA[:12]}" in statuses


async def test_a_run_is_a_permission_and_revocation_stops_the_next_run(tmp_path: Path):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), Policy(), lambda: datetime.now(UTC)
    )
    drafts = permission_drafts(SETTINGS)
    assert [(d.key, d.risk) for d in drafts] == [
        ("executables/tool/stemma", "external")
    ]
    assert drafts[0].params == {
        "args": ["{tool}/stemma.js", "check"],
        "timeout_ms": None,
        "network": "none",
    }
    requests = await ledger.submit(
        "authoring", "r1", SHA, drafts, requested_by="author"
    )
    ops = Approver("ops", frozenset({"operator"}))
    await ledger.decide(
        requests[0].id, "approve", ops, decision_id="d", expected_version=1
    )
    grants = await ledger.grants("authoring", "r1")
    runner = Runner()
    caps = HostCapabilities(
        Gate(),
        Capture(),
        SETTINGS,
        executables=ExecutablesBindingConfig({"stemma": binding(runner)}),
        permissions=PermissionBindingConfig(ledger, "authoring", "r1", grants),
    )
    tool = caps.context(scope()).executables().tool("stemma")
    assert (await tool.run()).exit_code == 0
    await ledger.revoke(ledger._state.granted[requests[0].id], "audit", ops)
    with pytest.raises(ExecutableError) as denied:
        await tool.run()
    assert denied.value.code == "permission_denied" and len(runner.jobs) == 1


async def test_an_application_cannot_widen_the_approved_prefix():
    runner = Runner()
    for declared in (
        {"tools": [{"id": "stemma"}]},
        {"tools": [{"id": "stemma", "args": ["-e", "code"]}]},
    ):
        with pytest.raises(ExecutableError) as refused:
            create_executables(
                parse_declaration(declared), {"stemma": binding(runner)}, Concurrency()
            )
        assert refused.value.code == "unknown_tool"
    assert runner.jobs == []


async def test_a_caller_argument_cannot_name_an_asset():
    runner = Runner()
    executables = create_executables(
        parse_declaration(DECLARED), {"stemma": binding(runner)}, Concurrency()
    )
    for args in (["{tool}/stemma.js"], ["{tool}/nope"], ["{tool}"]):
        with pytest.raises(ExecutableError) as refused:
            await executables.tool("stemma").run(args)
        assert refused.value.code == "invalid_request"
    await executables.tool("stemma").run(["{work}/project"])
    assert runner.jobs[0].args == ("{work}/project",)


async def test_timeout_ms_only_lowers_the_operator_ceiling():
    runner = Runner()
    declared = {"tools": [{**DECLARED["tools"][0], "timeout_ms": 10**9}]}
    executables = create_executables(
        parse_declaration(declared),
        {"stemma": binding(runner, limits=Limits(wall_clock_ms=5000))},
        Concurrency(),
    )
    await executables.tool("stemma").run()
    assert runner.jobs[0].wall_clock_ms == 5000


def test_creating_the_client_admits_first():
    with pytest.raises(ExecutableError) as refused:
        create_executables(parse_declaration(DECLARED), {}, Concurrency())
    assert refused.value.code == "unknown_tool"


async def test_the_audit_names_the_whole_digest():
    capture = Capture()
    config = ExecutablesBindingConfig({"stemma": binding(Runner())})
    caps = HostCapabilities(Gate(), capture, SETTINGS, executables=config)
    await caps.context(scope()).executables().tool("stemma").run()
    assert any(f"sha256={SHA} " in status for _, status in capture.frames)
