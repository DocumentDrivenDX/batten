"""The launcher, watchdog and kill path, driven by stub binaries (no real browser)."""

import asyncio
import json
import os
import sys
import time

import pytest
from batten.browser import BrowserError
from batten.chromium import ChromiumSandbox
from batten.chromium._reap import reap_stale
from batten.chromium._sandbox import Attested
from batten.chromium._watch import Watchdog, sample_tree
from batten.chromium.qualify import make_sandbox, new_fixture, run_stubs
from chromium_support import SANDBOX, job, stub

pytestmark = pytest.mark.skipif(not hasattr(os, "killpg"), reason="needs POSIX groups")
ATTESTED = Attested(frozenset({SANDBOX}))
PIN_MISMATCH = "browser binary does not match its pin"


def sandbox_for(pin, **changes) -> ChromiumSandbox:
    return ChromiumSandbox(pin, ATTESTED, **changes)


async def test_the_child_gets_only_the_scrubbed_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABRICKS_CLIENT_SECRET", "fabricated-host-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fabricated-host-secret")
    seen = tmp_path / "seen.json"
    pin = stub(
        tmp_path,
        f"open({str(seen)!r}, 'w').write(__import__('json').dumps(dict(os.environ)))\ntime.sleep(30)\n",
    )
    root = tmp_path / "jobs"
    root.mkdir()
    box = sandbox_for(pin, root=root)
    with pytest.raises(BrowserError):
        await box.render(job(wall_clock_ms=1500))
    keys = set(json.loads(seen.read_text()))
    assert keys <= {"HOME", "TMPDIR", "LANG", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    assert {"HOME", "TMPDIR", "LANG"} <= keys
    assert "fabricated-host-secret" not in seen.read_text()


async def test_a_hung_browser_is_killed_and_nothing_is_left(tmp_path):
    pin = stub(tmp_path, "time.sleep(60)\n")
    root = tmp_path / "jobs"
    root.mkdir()
    box = sandbox_for(pin, root=root)
    with pytest.raises(BrowserError) as error:
        await box.render(job(wall_clock_ms=1500))
    assert error.value.code == "render_limit"
    assert box.last_group is not None
    with pytest.raises(ProcessLookupError):
        os.killpg(box.last_group, 0)
    assert list(root.iterdir()) == []


async def test_a_binding_that_differs_from_the_provider_is_not_run(tmp_path):
    box = sandbox_for(stub(tmp_path, "time.sleep(1)\n"))
    for bad in (job(sandbox="other"), job(profile="p"), job(proxy="x:1")):
        with pytest.raises(BrowserError) as error:
            await box.render(bad)
        assert error.value.code == "unavailable"


async def test_memory_and_process_runaways_are_killed_by_the_watchdog(tmp_path):
    fixture = new_fixture()  # not started: the stub cases touch no network
    started = time.monotonic()
    results = await run_stubs(fixture, lambda pin: make_sandbox(pin, fixture))
    assert results == {"allocates-without-bound": "killed", "forks": "killed"}
    # The watchdog, not the 15 s job deadline, ended both.
    assert time.monotonic() - started < 8


async def test_kill_is_idempotent_and_safe_for_unknown_jobs(tmp_path):
    box = sandbox_for(stub(tmp_path, "time.sleep(1)\n"))
    await box.kill("nothing")
    await box.kill("nothing")


def test_the_tree_sample_counts_descendants_that_left_the_group():
    ps = "10 1 10 1000\n11 10 10 2000\n12 11 99 4000\n13 1 13 8000\n"
    assert sample_tree(10, lambda: ps) == ((1000 + 2000 + 4000) * 1024, 3)


async def test_the_watchdog_trips_on_disk_use(tmp_path):
    (tmp_path / "f").write_bytes(b"x" * 5000)
    dog = Watchdog(2**30, tmp_path, 1 << 40, 100, 1000, runner=lambda: "")
    dog.check()
    assert dog.tripped == "disk"


async def test_only_directories_of_dead_hosts_are_reaped(tmp_path):
    dead, live, unlocked = (tmp_path / f"batten-browser-{n}" for n in "abc")
    for directory in (dead, live, unlocked):
        directory.mkdir()
    (dead / "job.lock").write_text(json.dumps({"host": 2**22 + 1234567, "group": 1}))
    (live / "job.lock").write_text(json.dumps({"host": os.getppid(), "group": 1}))
    assert reap_stale(tmp_path) == 1
    assert not dead.exists() and live.exists() and unlocked.exists()
    await asyncio.sleep(0)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc only")
async def test_a_same_user_child_cannot_read_the_hosts_environment(tmp_path):
    from batten.chromium._harden import harden_host

    assert harden_host()
    seen = tmp_path / "readable"
    body = (
        "try:\n    open(f'/proc/{os.getppid()}/environ').read(1); r = 'true'\n"
        f"except OSError:\n    r = 'false'\nopen({str(seen)!r}, 'w').write(r)\ntime.sleep(30)\n"
    )
    box = sandbox_for(stub(tmp_path, body))
    with pytest.raises(BrowserError):
        await box.render(job(wall_clock_ms=1500))
    assert seen.read_text() == "false"


async def test_qualification_can_pass_supplied_libraries_to_the_browser(tmp_path):
    fx = new_fixture()
    await fx.start()
    try:
        pin = stub(tmp_path, "pass\n")
        box = make_sandbox(pin, fx, libraries="/supplied/libs:/more")
    finally:
        await fx.stop()
    assert box.libraries == "/supplied/libs:/more"
    assert make_sandbox(pin, fx).libraries is None


def test_the_qualify_command_line_takes_libraries(monkeypatch):
    from batten.chromium import qualify

    seen = {}

    async def fake(binary, nosandbox=False, libraries=None):
        seen.update(binary=str(binary), nosandbox=nosandbox, libraries=libraries)
        return {}

    monkeypatch.setattr(qualify, "qualify", fake)
    qualify.main(["/b", "--no-sandbox", "--libraries", "/a:/b"])
    assert seen == {"binary": "/b", "nosandbox": True, "libraries": "/a:/b"}


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="needs /proc")
def test_a_killed_process_nobody_has_waited_for_is_not_left_behind():
    import subprocess

    from batten.chromium.qualify import _gone

    child = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    try:
        for _ in range(100):  # it exits at once and stays a zombie until waited for
            if _gone(child.pid):
                break
            time.sleep(0.05)
        assert _gone(child.pid)
    finally:
        child.wait()


async def test_a_same_size_rewrite_with_restored_mtime_is_caught_on_the_next_render(
    tmp_path,
):
    pin = stub(tmp_path, "time.sleep(1)\n")
    box = sandbox_for(pin, root=tmp_path / "jobs")
    (tmp_path / "jobs").mkdir()
    pin.verify()
    info = pin.path.stat()
    original = pin.path.read_bytes()
    pin.path.write_bytes(original.replace(b"sleep(1)", b"sleep(2)"))
    os.utime(pin.path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert pin.path.stat().st_size == info.st_size
    with pytest.raises(BrowserError) as error:
        await box.render(job())
    assert error.value.code == "unavailable"
    assert error.value.detail == PIN_MISMATCH


async def test_a_swap_after_the_check_and_before_the_spawn_is_refused(tmp_path):
    pin = stub(tmp_path, "time.sleep(1)\n")
    (tmp_path / "jobs").mkdir()

    class Swapped(ChromiumSandbox):
        def _check(self, job):
            super()._check(job)
            self.pin.path.write_text(self.pin.path.read_text() + "# swapped\n")

    box = Swapped(pin, ATTESTED, root=tmp_path / "jobs")
    with pytest.raises(BrowserError) as error:
        await box.render(job())
    assert error.value.code == "unavailable"
    assert error.value.detail == PIN_MISMATCH


async def test_a_pin_rejection_leaves_no_proxy_listener_open(tmp_path):
    pin = stub(tmp_path, "time.sleep(1)\n")
    (tmp_path / "jobs").mkdir()
    ports: list[int] = []

    class Recording(ChromiumSandbox):
        def _spawn(self, job, directory, port):
            ports.append(port)
            self.pin.path.write_text(self.pin.path.read_text() + "# swapped\n")
            return super()._spawn(job, directory, port)

    box = Recording(pin, ATTESTED, root=tmp_path / "jobs")
    with pytest.raises(BrowserError) as error:
        await box.render(job())
    assert error.value.detail == PIN_MISMATCH
    assert len(ports) == 1
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", ports[0])
