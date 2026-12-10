"""Runs inside a Databricks serverless job: Batten's headless browser provider on a real Linux
`chrome-headless-shell`.

Arguments: the Unity Catalog volume directory holding `sources.tar.gz`, `config.json`
(`archive`, `archive_sha256`) and the browser archive named there. Prints one
`RESULT ok|FAIL name detail` line per check and `INFO name value` lines for facts that are
observed, not judged. It writes only to temporary space and to `out.txt` beside the config; it
prints no environment variable. The browser starts with the provider's scrubbed environment."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import site
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

failures: list[str] = []
lines: list[str] = []


def emit(line: str) -> None:
    """Print and rewrite `out.txt` whole (a volume does not support appending)."""
    print(line, flush=True)
    lines.append(line)
    (Path(sys.argv[1]) / "out.txt").write_text("\n".join(lines) + "\n")


def result(name: str, ok: bool, detail: object = "") -> bool:
    if not ok:
        failures.append(name)
    emit(f"RESULT {'ok' if ok else 'FAIL'} {name} {str(detail)[:900]}")
    return ok


def info(name: str, value: object) -> None:
    emit(f"INFO {name} {str(value)[:600]}")


def sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError as error:
        return f"unreadable: {type(error).__name__}"


def unpack(volume: Path) -> tuple[Path, dict[str, str]]:
    work = Path(tempfile.mkdtemp(prefix="batten-browser-"))
    with tarfile.open(volume / "sources.tar.gz") as archive:
        archive.extractall(work, filter="data")
    for source in ("batten-storage", "batten", "batten-local"):
        site.addsitedir(str(work / "packages" / source / "src"))
    config: dict[str, str] = json.loads((volume / "config.json").read_text())
    return work, config


def environment() -> None:
    info("machine", platform.machine())
    info("uid", os.getuid())
    info("os-release", " | ".join(read("/etc/os-release").splitlines()[:2]))
    info("kernel", os.uname().release)
    info("max_user_namespaces", read("/proc/sys/user/max_user_namespaces"))
    info(
        "unprivileged_userns_clone", read("/proc/sys/kernel/unprivileged_userns_clone")
    )
    info("cgroup pids.max", read("/sys/fs/cgroup/pids.max"))
    info("cgroup memory.max", read("/sys/fs/cgroup/memory.max"))
    info("tmp free bytes", shutil.disk_usage(tempfile.gettempdir()).free)
    info("openssl on the path", shutil.which("openssl"))
    status = read("/proc/self/status")
    info("NoNewPrivs", [row for row in status.splitlines() if "NoNewPrivs" in row])


def start(binary: Path, nosandbox: bool) -> tuple[bool, str]:
    """The provider's own start-up probe: scrubbed environment, throwaway profile."""
    with tempfile.TemporaryDirectory(prefix="batten-start-") as scratch:
        command = [str(binary), "--headless", "--disable-gpu"]
        command += [f"--user-data-dir={scratch}/p"]
        command += ["--no-sandbox"] if nosandbox else []
        try:
            done = subprocess.run(
                [*command, "--dump-dom", "about:blank"],
                env={"HOME": scratch, "TMPDIR": scratch, "LANG": "C"},
                capture_output=True,
                timeout=40,
                check=False,
                cwd=scratch,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return False, f"{type(error).__name__}: {error}"
        tail = done.stderr.decode("utf-8", "replace")[-500:]
        return done.returncode == 0, f"exit {done.returncode} {tail}"


def provision(volume: Path, config: dict[str, str], work: Path) -> Path | None:
    archive = volume / config["archive"]
    ok = sha256(archive) == config["archive_sha256"]
    if not result("archive sha256 matches", ok, archive.stat().st_size):
        return None
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(work / "browser")
    found = sorted((work / "browser").rglob("chrome-headless-shell"))
    if not result("chrome-headless-shell in the archive", bool(found), len(found)):
        return None
    # `ZipFile.extractall` drops the mode bits; `unzip` would keep them.
    for path in found[0].parent.iterdir():
        if path.is_file():
            path.chmod(0o755)
    return found[0]


def libraries(binary: Path) -> list[str]:
    done = subprocess.run(
        ["ldd", str(binary)], capture_output=True, text=True, check=False
    )
    return [row.split()[0] for row in done.stdout.splitlines() if "not found" in row]


def qualify(binary: Path, nosandbox: bool, work: Path) -> None:
    command = [sys.executable, "-m", "batten.chromium.qualify", str(binary)]
    command += ["--no-sandbox"] if nosandbox else []
    paths = [str(work / "packages" / p / "src") for p in ("batten-storage", "batten")]
    paths.append(str(work / "packages/batten-local/src"))
    try:
        done = subprocess.run(
            command,
            env={
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "PYTHONPATH": os.pathsep.join(paths),
            },
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        result(
            "conformance catalogue qualified"
            + (" without the sandbox" if nosandbox else " with the sandbox"),
            False,
            f"{type(error).__name__}: {error}",
        )
        return
    rows = done.stdout.splitlines()
    wrong = [r for r in rows if ": " in r and not r.startswith("qualified")][:60]
    info("conformance outcomes", "; ".join(wrong))
    detail = (
        "qualified" if "qualified=True" in rows else done.stderr[-700:] or rows[-5:]
    )
    result(
        "conformance catalogue qualified"
        + (" without the sandbox" if nosandbox else " with the sandbox"),
        "qualified=True" in rows,
        detail,
    )


def binding(binary: Path, nosandbox: bool) -> None:
    from batten.browser import Limits
    from batten.chromium import BinaryPin, ChromiumConfig, SourceConfig
    from batten.chromium.config import build_browser_binding, identity
    from batten.hosting.databricks._browser import BrowserOperator, check_browser

    pin = BinaryPin(binary, sha256(binary))
    info("binary sha256", pin.sha256)
    info("binary identity", identity(pin, pin.sha256))
    sandbox = identity(pin, pin.sha256) + ("+nosandbox" if nosandbox else "")
    source = SourceConfig(
        sandbox=sandbox,
        hosts=("brand.example.com/public",),
        approved_by="batten-test-operator",
        limits=Limits(refusal_floor_ms=5000),
    )
    config = ChromiumConfig(
        sources={"brand": source},
        binary=binary,
        sha256=pin.sha256,
        own_hosts=("workspace.example.invalid",),
    )
    try:
        check_browser(True, BrowserOperator(config, allow_nosandbox=nosandbox))
        built = build_browser_binding(config)
        result("host binding built", True, type(built).__name__)
    except Exception as error:
        result("host binding built", False, f"{type(error).__name__}: {error}")


def main() -> int:
    volume = Path(sys.argv[1])
    work, config = unpack(volume)
    environment()
    if not config["archive"]:  # `--arch`: facts only, no browser was uploaded
        return 0
    binary = provision(volume, config, work)
    if binary is None:
        return 1
    info("file header", binary.read_bytes()[:20].hex())
    try:
        done = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, check=False
        )
    except OSError as error:
        result("chrome-headless-shell --version", False, f"OSError: {error}")
        return 1
    result("chrome-headless-shell --version", done.returncode == 0, done.stdout.strip())
    missing = libraries(binary)
    result("no missing shared libraries", not missing, missing)
    with_sandbox, with_detail = start(binary, False)
    info("starts with its sandbox", f"{with_sandbox} {with_detail}")
    without, without_detail = start(binary, True)
    info("starts without its sandbox", f"{without} {without_detail}")
    # Only one mode needs to work: a container that blocks the setuid sandbox (the common
    # case `ADR-019` and `_browser.py` are built around) is expected to need `--no-sandbox`.
    if not result(
        "starts in at least one mode",
        with_sandbox or without,
        (with_detail, without_detail),
    ):
        return 1
    nosandbox = not with_sandbox
    info("mode used below", "no-sandbox" if nosandbox else "sandbox")
    binding(binary, nosandbox)
    qualify(binary, nosandbox, work)
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    emit("FAILED: " + ", ".join(failures) if failures else "ALL OK")
    if code:  # the job runtime reports even SystemExit(0) as a failure
        raise SystemExit(code)
