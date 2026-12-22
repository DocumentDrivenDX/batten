import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from batten.executables import (
    Asset,
    Concurrency,
    ExecutableError,
    Job,
    Limits,
    ToolBinding,
    create_executables,
    parse_declaration,
)
from batten.pinned import Isolation, LocalRunner, digest_of, profile

FOUND = shutil.which("bun")
BUN = os.path.realpath(FOUND) if FOUND else ""
pytestmark = pytest.mark.skipif(not BUN, reason="needs a Bun binary to pin")

SCRIPT = """
const fs = require("fs");
const net = require("net");
const mode = process.argv[2];
if (mode === "files") {
  fs.mkdirSync("out", { recursive: true });
  fs.writeFileSync("out/b.txt", fs.readFileSync("in/a.txt", "utf8").toUpperCase());
  fs.unlinkSync("in/gone.txt");
  fs.symlinkSync("/etc/hosts", "link");
  const stdin = fs.readFileSync(0, "utf8");
  console.log(JSON.stringify({ env: Object.keys(process.env).sort(), cwd: process.cwd(), stdin }));
} else if (mode === "connect") {
  const socket = net.connect(Number(process.argv[3]), "127.0.0.1");
  socket.on("connect", () => { console.log("connected"); process.exit(0); });
  socket.on("error", (e) => { console.log("refused " + e.code); process.exit(3); });
} else if (mode === "escape") {
  try { fs.writeFileSync(process.argv[3], "x"); console.log("wrote"); }
  catch (e) { console.log("refused " + e.code); }
} else if (mode === "child") {
  const child = Bun.spawn(["/bin/sleep", "30"]);
  child.unref();
  console.log(String(child.pid));
} else if (mode === "spin") {
  for (;;) {}
} else if (mode === "flood") {
  const line = "x".repeat(65536);
  for (;;) process.stdout.write(line);
}
"""


@pytest.fixture
def script(tmp_path: Path) -> Path:
    path = tmp_path / "tool.js"
    path.write_text(SCRIPT)
    return path


def make(script: Path, runner: LocalRunner, **changes):
    declared = {"tools": [{"id": "t", "args": ["{tool}/tool.js"]}]}
    binding = ToolBinding(
        runner,
        BUN,
        digest_of(BUN),
        "operator",
        {"tool.js": Asset(str(script), digest_of(str(script)))},
        unisolated=not runner.network_denied,
    )
    return create_executables(
        parse_declaration(declared), {"t": replace(binding, **changes)}, Concurrency()
    )


def leftovers() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("batten-exec-*")}


async def test_files_in_files_out_and_nothing_of_the_host_environment(script):
    before = leftovers()
    tool = make(script, LocalRunner()).tool("t")
    ran = await tool.run(
        ["files"],
        files={"in/a.txt": b"hello", "in/gone.txt": b"x", "same.txt": b"same"},
        stdin=b"from stdin",
    )
    assert ran.exit_code == 0, ran.stderr
    report = json.loads(ran.stdout)
    assert report["env"] == ["HOME", "LANG", "PATH", "TMPDIR"]
    assert report["cwd"].endswith("/work") and report["stdin"] == "from stdin"
    assert dict(ran.files) == {"out/b.txt": b"HELLO"}
    assert ran.removed == ("in/gone.txt",) and ran.skipped == ("link",)
    assert leftovers() <= before


async def test_the_network_is_denied_loopback_included(script):
    runner = LocalRunner()
    if not runner.network_denied:
        pytest.skip(f"no network isolation on this machine ({runner.isolation.kind})")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = str(listener.getsockname()[1])
        denied = await make(script, runner).tool("t").run(["connect", port])
        assert denied.exit_code == 3 and denied.stdout.startswith(b"refused")
        control = (
            await make(script, LocalRunner(Isolation("none")))
            .tool("t")
            .run(["connect", port])
        )
        assert control.stdout == b"connected\n"


@pytest.mark.skipif(
    sys.platform != "darwin", reason="writes are confined on macOS only"
)
async def test_writes_outside_the_run_are_refused_on_macos(script, tmp_path):
    target = tmp_path / "escaped.txt"
    ran = await make(script, LocalRunner()).tool("t").run(["escape", str(target)])
    assert ran.stdout.startswith(b"refused") and not target.exists()


async def test_a_changed_executable_or_asset_is_refused(script, tmp_path):
    runner = LocalRunner()
    for changes in (
        {"sha256": "0" * 64},
        {"executable": str(tmp_path / "missing")},
        {"assets": {"tool.js": Asset(str(script), "0" * 64)}},
    ):
        with pytest.raises(ExecutableError) as refused:
            await make(script, runner, **changes).tool("t").run(["files"])
        assert refused.value.code == "unavailable"


async def test_no_process_outlives_the_run(script):
    ran = await make(script, LocalRunner()).tool("t").run(["child"])
    child = int(ran.stdout)
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        await asyncio.sleep(0.05)
    pytest.fail("the child the program started is still running")


async def test_a_spinning_program_is_killed_at_the_wall_clock(script):
    before = leftovers()
    tool = make(script, LocalRunner(), limits=Limits(wall_clock_ms=1500)).tool("t")
    with pytest.raises(ExecutableError) as limit:
        await tool.run(["spin"])
    assert limit.value.code == "run_limit"
    await asyncio.sleep(0.1)
    assert leftovers() <= before


async def test_flooding_stdout_stops_at_its_ceiling(script):
    limits = Limits(stdout_bytes=1 << 20, wall_clock_ms=20_000)
    with pytest.raises(ExecutableError) as limit:
        await make(script, LocalRunner(), limits=limits).tool("t").run(["flood"])
    assert limit.value.code == "run_limit"


def test_the_profile_refuses_a_path_it_cannot_quote():
    with pytest.raises(ValueError):
        profile((Path('/tmp/a"b'),))


async def test_a_job_that_asks_for_the_network_is_refused(script):
    runner = LocalRunner()
    job = Job("j", BUN, digest_of(BUN), (), (), (), b"", Limits(), 1000, network=True)
    with pytest.raises(ExecutableError) as refused:
        await runner.run(job)
    assert refused.value.code == "unavailable"
