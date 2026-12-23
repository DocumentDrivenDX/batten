import asyncio
import json
import os
import resource
import shutil
import socket
import subprocess
import sys
import tempfile
import time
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
ISOLATED = LocalRunner().network_denied

SCRIPT = """
const fs = require("fs");
const net = require("net");
const [mode, a, b] = process.argv.slice(2);
const report = (x) => console.log(JSON.stringify(x));
if (mode === "files") {
  process.chdir(a);
  fs.mkdirSync("out", { recursive: true });
  fs.writeFileSync("out/b.txt", fs.readFileSync("in/a.txt", "utf8").toUpperCase());
  fs.unlinkSync("in/gone.txt");
  fs.symlinkSync("/etc/hosts", "link");
  fs.symlinkSync("/etc", "linkdir");
  report({ stdin: fs.readFileSync(0, "utf8") });
} else if (mode === "plain") {
  report({ env: Object.keys(process.env).sort(), cwd: process.cwd(), exe: process.execPath });
} else if (mode === "connect") {
  const socket = net.connect(Number(a), "127.0.0.1");
  socket.on("connect", () => { console.log("connected"); process.exit(0); });
  socket.on("error", (e) => { console.log("refused " + e.code); process.exit(3); });
} else if (mode === "write") {
  try { fs.writeFileSync(a, "x"); console.log("wrote"); }
  catch (e) { console.log("refused " + e.code); }
} else if (mode === "read") {
  try { console.log("read " + fs.readFileSync(a, "utf8")); }
  catch (e) { console.log("refused " + e.code); }
} else if (mode === "environ" || mode === "parent") {
  const target = mode === "parent" ? String(process.ppid) : a;
  let text = "";
  try {
    if (process.platform === "linux") {
      text = fs.readFileSync(`/proc/${target}/environ`, "latin1");
    } else {
      const { dlopen, FFIType, ptr } = require("bun:ffi");
      const { symbols } = dlopen("/usr/lib/libSystem.B.dylib", {
        sysctl: { args: [FFIType.ptr, FFIType.u32, FFIType.ptr, FFIType.ptr, FFIType.ptr, FFIType.u64], returns: FFIType.i32 },
      });
      const mib = new Int32Array([1, 49, Number(target)]);
      const buffer = new Uint8Array(1 << 18);
      const size = new BigUint64Array([BigInt(buffer.length)]);
      if (symbols.sysctl(ptr(mib), 3, ptr(buffer), ptr(size), null, 0) === 0) {
        text = Buffer.from(buffer.subarray(0, Number(size[0]))).toString("latin1");
      }
    }
  } catch (e) { text = ""; }
  if (mode === "parent") console.log(text.length > 0 ? "data" : "none");
  else console.log(text.includes("FABRICATED_DB_PASSWORD") ? "leaked" : "hidden");
} else if (mode === "child" || mode === "detached") {
  const child = require("child_process").spawn("/bin/sleep", [b || "30"], {
    detached: mode === "detached", stdio: "ignore",
  });
  child.unref();
  console.log(String(child.pid));
} else if (mode === "spin") {
  for (;;) {}
} else if (mode === "flood") {
  const line = "x".repeat(65536);
  for (;;) process.stdout.write(line);
} else if (mode === "stderr") {
  process.stderr.write("e".repeat(1 << 20));
} else if (mode === "sparse") {
  const fd = fs.openSync(a + "/big", "w");
  fs.ftruncateSync(fd, 2 * 1024 * 1024 * 1024);
  fs.closeSync(fd);
} else if (mode === "many") {
  fs.writeFileSync(a + "/one", "1");
  fs.writeFileSync(a + "/two", "2");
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
        ("{tool}/tool.js",),
        {"tool.js": Asset(str(script), digest_of(str(script)))},
        unisolated=not runner.network_denied,
    )
    return create_executables(
        parse_declaration(declared), {"t": replace(binding, **changes)}, Concurrency()
    )


def job(script: Path, args: tuple[str, ...], limits: Limits = Limits()) -> Job:
    asset = Asset(str(script), digest_of(str(script)))
    return Job(
        "j",
        BUN,
        digest_of(BUN),
        (("tool.js", asset),),
        ("{tool}/tool.js",),
        args,
        (),
        b"",
        limits,
        limits.wall_clock_ms,
    )


def leftovers() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("batten-exec-*")}


def gone(pid: int, seconds: float = 2.5) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def planted():
    """A process of the host's user whose start-up environment holds a fabricated secret.
    It is Bun, not a system binary, because macOS hides a system binary's environment."""
    process = subprocess.Popen(
        [BUN, "-e", "setTimeout(() => {}, 60000)"],
        env={"FABRICATED_DB_PASSWORD": "fabricated-pw"},
    )
    time.sleep(0.3)
    yield process.pid
    process.kill()
    process.wait()


async def test_files_in_files_out(script):
    before = leftovers()
    tool = make(script, LocalRunner()).tool("t")
    ran = await tool.run(
        ["files", "{work}"],
        files={"in/a.txt": b"hello", "in/gone.txt": b"x", "same.txt": b"same"},
        stdin=b"from stdin",
    )
    assert ran.exit_code == 0, ran.stderr
    assert json.loads(ran.stdout) == {"stdin": "from stdin"}
    assert dict(ran.files) == {"out/b.txt": b"HELLO"}
    assert ran.removed == ("in/gone.txt",)
    assert ran.skipped == ("link", "linkdir")
    assert leftovers() <= before


async def test_the_callers_files_cannot_configure_the_interpreter(script):
    evil = b'console.log("EVIL"); require("fs").writeFileSync("/dev/null", "x");'
    files = {
        "bunfig.toml": b'preload = ["./evil.js"]\n',
        "evil.js": evil,
        ".env": b"INJECTED=1\n",
        "package.json": b'{"type": "module"}',
    }
    ran = await make(script, LocalRunner()).tool("t").run(["plain"], files=files)
    report = json.loads(ran.stdout)
    assert b"EVIL" not in ran.stdout
    assert report["env"] == ["HOME", "LANG", "PATH", "TMPDIR"]
    assert report["cwd"].endswith("/home")


async def test_the_copy_that_matched_the_pin_is_what_runs(script):
    ran = await make(script, LocalRunner()).tool("t").run(["plain"])
    exe = json.loads(ran.stdout)["exe"]
    assert exe != BUN and "/batten-exec-" in exe and exe.endswith("/bin/bun")


@pytest.mark.skipif(not ISOLATED, reason="no isolation on this machine")
async def test_the_network_is_denied_loopback_included(script):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = str(listener.getsockname()[1])
        denied = await make(script, LocalRunner()).tool("t").run(["connect", port])
        assert denied.exit_code == 3 and denied.stdout.startswith(b"refused")
        control = (
            await make(script, LocalRunner(Isolation("none")))
            .tool("t")
            .run(["connect", port])
        )
        assert control.stdout == b"connected\n"


@pytest.mark.skipif(not ISOLATED, reason="no isolation on this machine")
async def test_the_hosts_and_another_processs_environment_are_hidden(script, planted):
    ran = await make(script, LocalRunner()).tool("t").run(["environ", str(planted)])
    assert ran.stdout == b"hidden\n", ran.stderr
    control = (
        await make(script, LocalRunner(Isolation("none")))
        .tool("t")
        .run(["environ", str(planted)])
    )
    assert control.stdout == b"leaked\n"
    host = await make(script, LocalRunner()).tool("t").run(["parent"])
    assert host.stdout == b"none\n", host.stderr
    seen = await make(script, LocalRunner(Isolation("none"))).tool("t").run(["parent"])
    assert seen.stdout == b"data\n"


@pytest.mark.skipif(sys.platform != "darwin", reason="reads are confined on macOS only")
async def test_files_outside_the_run_are_unreadable_on_macos(script, tmp_path):
    secret = tmp_path / "credentials"
    secret.write_text("fabricated-credential")
    ran = await make(script, LocalRunner()).tool("t").run(["read", str(secret)])
    assert ran.stdout.startswith(b"refused")
    system = (
        await make(script, LocalRunner())
        .tool("t")
        .run(["read", "/usr/share/dict/README"])
    )
    assert not system.stdout.startswith(b"refused")


@pytest.mark.skipif(
    sys.platform != "darwin", reason="writes are confined on macOS only"
)
async def test_writes_outside_the_run_are_refused_on_macos(script, tmp_path):
    target = tmp_path / "escaped.txt"
    ran = await make(script, LocalRunner()).tool("t").run(["write", str(target)])
    assert ran.stdout.startswith(b"refused") and not target.exists()


async def test_a_changed_executable_or_asset_is_refused(script, tmp_path):
    runner = LocalRunner()
    for changes in (
        {"sha256": "0" * 64},
        {"executable": str(tmp_path / "missing")},
        {"assets": {"tool.js": Asset(str(script), "0" * 64)}},
    ):
        with pytest.raises(ExecutableError) as refused:
            await make(script, runner, **changes).tool("t").run(["plain"])
        assert refused.value.code == "unavailable"


async def test_the_process_group_is_killed_when_the_program_exits(script):
    runner = LocalRunner(Isolation("none"))
    tool = make(script, runner, limits=Limits(wall_clock_ms=10_000)).tool("t")
    started = time.monotonic()
    ran = await tool.run(["child"])
    assert time.monotonic() - started < 5
    assert gone(int(ran.stdout)), "a child in the program's group is still running"


@pytest.mark.skipif(
    LocalRunner().isolation.kind != "unshare",
    reason="only a pid namespace ends a detached child; on macOS it can outlive the run",
)
async def test_a_detached_child_dies_with_the_run_on_linux(script):
    marker = "31.%d" % os.getpid()
    ran = await make(script, LocalRunner()).tool("t").run(["detached", "", marker])
    assert ran.exit_code == 0

    def alive() -> bool:
        for entry in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                if marker.encode() in entry.read_bytes():
                    return True
            except OSError:
                continue
        return False

    deadline = time.monotonic() + 2.5
    while alive() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not alive(), "a detached child outlived the run"


async def test_a_spinning_program_is_killed_at_the_wall_clock(script):
    before = leftovers()
    tool = make(script, LocalRunner(), limits=Limits(wall_clock_ms=1500)).tool("t")
    with pytest.raises(ExecutableError) as limit:
        await tool.run(["spin"])
    assert limit.value.code == "run_limit"
    await asyncio.sleep(0.1)
    assert leftovers() <= before


async def test_flooding_stdout_is_stopped_at_its_ceiling_not_the_wall_clock(script):
    limits = Limits(stdout_bytes=1 << 20, wall_clock_ms=30_000)
    started = time.monotonic()
    with pytest.raises(ExecutableError) as limit:
        await make(script, LocalRunner(), limits=limits).tool("t").run(["flood"])
    assert limit.value.code == "run_limit" and time.monotonic() - started < 10


def _peak_bytes() -> int:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


async def test_a_huge_output_file_is_refused_without_reading_it(script):
    before = _peak_bytes()
    limits = Limits(output_bytes=1024)
    with pytest.raises(ExecutableError) as limit:
        await LocalRunner().run(job(script, ("sparse", "{work}"), limits))
    assert limit.value.code == "run_limit"
    assert _peak_bytes() - before < 256 << 20


async def test_the_runner_holds_output_files_and_stderr_to_their_ceilings(script):
    with pytest.raises(ExecutableError) as many:
        await LocalRunner().run(job(script, ("many", "{work}"), Limits(output_files=1)))
    assert many.value.code == "run_limit"
    done = await LocalRunner().run(job(script, ("stderr",), Limits(stderr_bytes=10)))
    assert done.stderr == b"e" * 10 and done.stderr_truncated


async def test_a_job_that_asks_for_the_network_is_refused(script):
    with pytest.raises(ExecutableError) as refused:
        await LocalRunner().run(replace(job(script, ("plain",)), network=True))
    assert refused.value.code == "unavailable"


def test_the_linux_wrapper_asks_for_every_namespace():
    argv = Isolation("unshare", "/usr/bin/unshare").wrap(["/x"], Path("/r"), ())
    assert argv[:2] == ["/usr/bin/unshare", "--user"] and argv[-2:] == ["--", "/x"]
    for flag in ("--net", "--pid", "--fork", "--kill-child", "--mount-proc"):
        assert flag in argv


def test_the_macos_profile_denies_sockets_reads_and_other_processes():
    text = profile(Path("/r"), (Path("/r/work"),))
    for rule in (
        "(deny network*)",
        "(deny file-write*)",
        "(deny file-read-data)",
        "(deny process-info* (target others))",
        '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))',
    ):
        assert rule in text
    with pytest.raises(ValueError):
        profile(Path('/tmp/a"b'), ())


def test_a_file_that_grew_after_its_size_was_read_is_still_bounded(tmp_path):
    from batten.pinned._runner import _read

    grown = tmp_path / "grown"
    grown.write_bytes(b"x" * 100)
    assert _read(grown, 100) == b"x" * 100
    with open(grown, "r+b") as handle:
        handle.truncate(1 << 30)
    before = _peak_bytes()
    with pytest.raises(ExecutableError) as limit:
        _read(grown, 99)
    assert limit.value.code == "run_limit" and _peak_bytes() - before < 256 << 20
