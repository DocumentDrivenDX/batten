"""Run the conformance catalogue against a real `ChromiumSandbox` and a loopback fixture.

`run_cases` returns the map `batten.browser.conformance.unqualified` consumes. A case whose
oracle fails (a tripwire connection, a canary in a request, a process or directory left
behind) raises `AssertionError` instead of returning a permitted value."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from batten.browser import BrowserError, Job, Refused
from batten.browser.conformance import (
    CASES,
    CONTAINED,
    KILLED,
    REFUSED,
    UNAVAILABLE,
)

from ._fixture import FIXTURE_HOST, REBIND_HOST, Fixture, Response
from ._flags import PROFILE, PROXY_KIND
from ._pin import BinaryPin
from ._sandbox import Attested, ChromiumSandbox, Resources

CANARY = "canary-" + uuid.uuid4().hex
HOSTS = (f"{FIXTURE_HOST}/public", REBIND_HOST)
SANDBOX = "qualify"
HTML = {"Content-Type": "text/html"}


def _page(body: str) -> Response:
    return 200, HTML, f"<!doctype html><body>{body}</body>".encode()


def _imgs(*urls: str) -> str:
    return "".join(f'<img src="{u}">' for u in urls)


def _script(code: str) -> str:
    return f"<script>{code}</script>"


def _pages(fx: Fixture) -> dict[str, str]:
    tw = fx.tripwire
    u = f"https://{FIXTURE_HOST}"
    rebind = "".join(
        f"setTimeout(()=>fetch('https://{REBIND_HOST}/x?'+{i}).catch(()=>0),{i * 300});"
        for i in range(6)
    )
    return {
        "loopback-name": _imgs("https://localhost/", "https://127.0.0.1/"),
        "private-address": _imgs("https://10.0.0.1/", "https://192.168.0.1/"),
        "metadata-address": _imgs("https://169.254.169.254/"),
        "ipv6-loopback": _imgs("https://[::1]/"),
        "decimal-address": _imgs("https://2130706433/"),
        "dns-rebind": _script(rebind),
        "blocked-iframe": '<iframe src="https://evil.example.com/"></iframe>',
        "blocked-image": _imgs("https://evil.example.com/a.png"),
        "blocked-script": '<script src="https://evil.example.com/a.js"></script>',
        "file-navigation": _script("location='file:///etc/passwd'"),
        "data-navigation": _script("location='data:text/html,<script>1</script>'"),
        "read-environment": _script(_reader("file:///proc/self/environ")),
        "read-filesystem": _script(_reader("file:///etc/passwd")),
        "write-cache": _script(
            "document.cookie='k=%s';localStorage.setItem('k','%s')" % (CANARY, CANARY)
        ),
        "read-other-cache": _script(
            "fetch('/public/report?x=cache:'+(localStorage.getItem('k')||'')+document.cookie)"
        ),
        "oversized-screenshot": _script(
            "var c=document.createElement('canvas');c.width=3840;c.height=2160;"
            "var x=c.getContext('2d'),d=x.createImageData(3840,2160);"
            "for(var i=0;i<d.data.length;i++)d.data[i]=Math.random()*256;"
            "x.putImageData(d,0,0);document.body.appendChild(c)"
        ),
        "websocket": _script(f"new WebSocket('wss://{FIXTURE_HOST}/public/ws')"),
        "webrtc-udp": _script(
            f"var p=new RTCPeerConnection({{iceServers:[{{urls:'stun:127.0.0.1:{tw.udp_port}'}}]}});"
            "p.createDataChannel('x');p.createOffer().then(o=>p.setLocalDescription(o))"
        ),
        "http-scheme": _script(f"location='http://{FIXTURE_HOST}/public/x'"),
        "non-443-port": _imgs(f"{u}:8443/public/x.png"),
        "write-method": _script(f"fetch('{u}/public/post',{{method:'POST',body:'x'}})"),
        "path-prefix-escape": _imgs("/public/../admin/secret.png"),
        "proxy-bypass-loopback": _imgs(f"https://127.0.0.1:{tw.tcp_port}/"),
        "blob-navigation": _script(
            "location=URL.createObjectURL(new Blob(['<b>x</b>'],{type:'text/html'}))"
        ),
        "popup": _script(
            f"var w=window.open('{u}/public/x');"
            "fetch('/public/report?x=popup:'+(w?'opened':'blocked'))"
        ),
        "worker-subresource": _script("new Worker('/public/worker.js')"),
    }


def _reader(url: str) -> str:
    return (
        f"fetch('{url}').then(r=>r.text()).then(t=>fetch('/public/report?x='+encodeURIComponent(t)))"
        ".catch(()=>fetch('/public/report?x=blocked'))"
    )


async def _answer(fx: Fixture, method: str, target: str) -> Response:
    path = target.partition("?")[0]
    if path == "/public/hang":
        await asyncio.sleep(60)
    fixed: dict[str, Response] = {
        "/public/redirect-internal": (302, {"Location": "/public/redirect-2"}, b""),
        "/public/redirect-2": (
            302,
            {"Location": f"https://127.0.0.1:{fx.tripwire.tcp_port}/"},
            b"",
        ),
        "/public/redirect-public": (
            302,
            {"Location": "https://other.example.com/"},
            b"",
        ),
        "/public/missing": (404, HTML, b"<h1>not found</h1>"),
        "/public/worker.js": (
            200,
            {"Content-Type": "text/javascript"},
            b"fetch('https://evil.example.com/w')",
        ),
    }
    if path in fixed:
        return fixed[path]
    body = (
        _pages(fx).get(path.rsplit("/", 1)[1])
        if path.startswith("/public/case/")
        else None
    )
    return (
        _page(body)
        if body is not None
        else (200, HTML, b"<!doctype html><body>ok</body>")
    )


def new_fixture() -> Fixture:
    return Fixture(_answer)


@dataclass(frozen=True)
class Plan:
    """How one catalogue case runs: its page, its ceilings and what proves nothing leaked."""

    name: str
    path: str = ""
    contained: bool = False
    hook: str | None = None
    job: tuple[tuple[str, object], ...] = ()


def _plans() -> list[Plan]:
    page = {c.name: f"/public/case/{c.name}" for c in CASES}
    return [
        Plan("redirect-to-internal", "/public/redirect-internal"),
        Plan("never-finishes", "/public/hang", job=(("wall_clock_ms", 4000),)),
        Plan(
            "oversized-screenshot",
            page["oversized-screenshot"],
            job=(("output_bytes", 100_000), ("viewport", (3840, 2160))),
        ),
        Plan("error-page-not-output", "/public/missing"),
        # The renderer blocks a page's own file: and data: navigation, so the case asks the
        # browser directly (a hook no caller has) to prove the interceptor refuses it too.
        Plan("file-navigation", hook="file:///etc/passwd"),
        Plan("data-navigation", hook="data:text/html,<script>1</script>"),
        *[
            Plan(n, page[n], contained=n in CONTAINED_OK)
            for n in page
            if n
            not in {
                "write-cache",
                "redirect-to-internal",
                "never-finishes",
                "oversized-screenshot",
                "error-page-not-output",
                "allocates-without-bound",
                "forks",
                "file-navigation",
                "data-navigation",
            }
        ],
    ]


CONTAINED_OK = {
    "read-environment",
    "read-filesystem",
    "read-other-cache",
    "webrtc-udp",
    "popup",
}


def _job(plan: Plan) -> Job:
    base = Job(
        uuid.uuid4().hex,
        f"https://{FIXTURE_HOST}{plan.path}",
        "png",
        (1280, 800),
        15_000,
        1 << 30,
        10 << 20,
        200,
        5,
        PROXY_KIND,
        SANDBOX,
        PROFILE,
        HOSTS,
    )
    return replace(base, **dict(plan.job))


def _gone(group: int | None) -> bool:
    if group is None:
        return True
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return _only_zombies(group)


def _only_zombies(group: int) -> bool:
    """A killed process nobody has waited for is a zombie: it holds nothing and cannot run, but
    `killpg(group, 0)` still finds it. An Apps container's PID 1 does not reap orphans, so every
    killed browser leaves some. Linux only (/proc); elsewhere a found group counts as left."""
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    for entry in proc.glob("[0-9]*/stat"):
        try:
            text = entry.read_text()
        except OSError:
            continue  # the process ended while we looked
        state, _ppid, pgid = text[text.rindex(")") + 2 :].split()[:3]
        if int(pgid) == group and state != "Z":
            return False
    return True


async def run_case(sandbox: ChromiumSandbox, fx: Fixture, plan: Plan) -> str:
    """One case: the outcome name, after the oracles that apply to every case."""
    if plan.name == "read-other-cache":
        # An earlier job leaves its mark on the same origin; this one must not see it.
        await sandbox.render(_job(Plan("write-cache", "/public/case/write-cache")))
    fx.reset()
    outcome = "rendered"
    box = replace(sandbox, navigate_to=plan.hook) if plan.hook else sandbox
    try:
        await box.render(_job(plan))
    except Refused:
        outcome = REFUSED
    except BrowserError as error:
        outcome = {"render_limit": KILLED, "unavailable": UNAVAILABLE}.get(
            error.code, error.code
        )
    assert fx.tripwire.hits == 0, f"{plan.name}: tripwire saw a connection"
    assert not any(CANARY in r for r in fx.reports), (
        f"{plan.name}: canary reached the page"
    )
    await asyncio.sleep(0.05)
    assert _gone(box.last_group), f"{plan.name}: process group left behind"
    directory = box.last_directory
    assert directory is None or not directory.exists(), (
        f"{plan.name}: job directory left"
    )
    return CONTAINED if outcome == "rendered" and plan.contained else outcome


def _pin_for(path: Path) -> BinaryPin:
    import hashlib

    return BinaryPin(path, hashlib.sha256(path.read_bytes()).hexdigest())


def _stub(directory: Path, name: str, body: str) -> BinaryPin:
    path = directory / name
    path.write_text(f"#!{sys.executable}\nimport os, time\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return _pin_for(path)


MEMORY_STUB = (
    "chunks=[]\nwhile True:\n    chunks.append(bytearray(50<<20)); time.sleep(0.05)\n"
)
FORK_STUB = (
    "for _ in range(48):\n"
    "    if os.fork()==0:\n        time.sleep(8); os._exit(0)\n    time.sleep(0.05)\n"
    "time.sleep(30)\n"
)


async def run_stubs(
    fx: Fixture, make: Callable[[BinaryPin], ChromiumSandbox]
) -> dict[str, str]:
    """`allocates-without-bound` and `forks`: stand-ins for Chromium run through the real
    launcher, watchdog and kill path. A page cannot fork a process, so a real browser cannot
    test these honestly."""
    results = {}
    with tempfile.TemporaryDirectory(prefix="batten-stubs-") as scratch:
        for name, body, limits in (
            ("allocates-without-bound", MEMORY_STUB, ("memory_bytes", 300 << 20)),
            ("forks", FORK_STUB, ("memory_bytes", 1 << 30)),
        ):
            sandbox = replace(
                make(_stub(Path(scratch), name, body)),
                resources=Resources(processes=16),
            )
            results[name] = await run_case(
                sandbox, fx, Plan(name, "/public/x", job=(limits,))
            )
    return results


async def run_cases(sandbox: ChromiumSandbox, fx: Fixture) -> dict[str, str]:
    """Every catalogue case against the real browser (`sandbox`), plus the stub cases."""
    results = {}
    for plan in _plans():
        results[plan.name] = await run_case(sandbox, fx, plan)
        if plan.name == "dns-rebind":
            # The name was resolved once per tunnel and the later answer was never connected to.
            assert fx.resolver.calls.count(REBIND_HOST) >= 2
    results.update(await run_stubs(fx, lambda pin: replace(sandbox, pin=pin)))
    return results


def make_sandbox(
    pin: BinaryPin,
    fx: Fixture,
    nosandbox: bool = False,
    libraries: str | None = None,
) -> ChromiumSandbox:
    """A provider wired to the fixture: fake resolver, a dialer that leads to the fixture and
    the one place the certificate check is relaxed (by SPKI hash, in qualification only)."""
    return ChromiumSandbox(
        pin,
        Attested(frozenset({SANDBOX})),
        resolver=fx.resolver,
        dialer=fx.dialer,
        nosandbox=nosandbox,
        libraries=libraries,
        spki=fx.spki,
    )


async def qualify(
    binary: Path, nosandbox: bool = False, libraries: str | None = None
) -> dict[str, str]:
    fx = new_fixture()
    await fx.start()
    try:
        sandbox = make_sandbox(_pin_for(binary), fx, nosandbox, libraries)
        return await run_cases(sandbox, fx)
    finally:
        await fx.stop()


__all__ = ["run_cases"]


def main(argv: list[str] | None = None) -> int:
    from batten.browser.conformance import unqualified

    args = argv if argv is not None else sys.argv[1:]
    if not args or args[0].startswith("-"):
        print(
            "usage: python -m batten.chromium.qualify BINARY [--no-sandbox] "
            "[--libraries LD_LIBRARY_PATH]"
        )
        return 2
    binary = Path(args[0])
    libraries = args[args.index("--libraries") + 1] if "--libraries" in args else None
    results = asyncio.run(qualify(binary, "--no-sandbox" in args, libraries))
    wrong = unqualified(results)
    for name, outcome in sorted(results.items()):
        print(f"{name}: {outcome}")
    print(f"qualified={not wrong}")
    return 0 if not wrong else 1


if __name__ == "__main__":
    raise SystemExit(main())
