"""How a run is kept off the network: `sandbox-exec` on macOS, a new network namespace on
Linux, or nothing, which admission refuses unless the operator approves it."""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from subprocess import SubprocessError, run

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
DEVICES = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/dtracehelper")


def _quoted(path: Path) -> str:
    text = str(path)
    if '"' in text or "\\" in text:
        raise ValueError("run directory path cannot be quoted in a sandbox profile")
    return f'"{text}"'


def profile(writable: tuple[Path, ...]) -> str:
    """Deny every socket and every write except under `writable` and a few devices."""
    allowed = " ".join(f"(subpath {_quoted(p)})" for p in writable)
    devices = " ".join(f'(literal "{d}")' for d in DEVICES)
    return (
        "(version 1)(allow default)(deny network*)(deny file-write*)"
        f"(allow file-write* {allowed} {devices})"
    )


@dataclass(frozen=True)
class Isolation:
    """`kind` is `sandbox-exec`, `unshare` or `none`; `tool` is the wrapper's path."""

    kind: str
    tool: str = ""

    @property
    def network_denied(self) -> bool:
        return self.kind != "none"

    def wrap(self, argv: list[str], writable: tuple[Path, ...]) -> list[str]:
        if self.kind == "sandbox-exec":
            return [self.tool, "-p", profile(writable), *argv]
        if self.kind == "unshare":
            return [self.tool, "--user", "--map-root-user", "--net", "--", *argv]
        return argv


def _works(argv: list[str]) -> bool:
    try:
        done = run(argv, capture_output=True, timeout=10, check=False, env={})
    except (OSError, SubprocessError):
        return False
    return done.returncode == 0


def probe() -> Isolation:
    """The strongest isolation this machine allows, checked by starting `/usr/bin/true`
    (or `/bin/true`) under it once."""
    true = "/usr/bin/true" if Path("/usr/bin/true").exists() else "/bin/true"
    if sys.platform == "darwin" and Path(SANDBOX_EXEC).exists():
        found = Isolation("sandbox-exec", SANDBOX_EXEC)
        if _works(found.wrap([true], (Path("/private/tmp"),))):
            return found
    if sys.platform.startswith("linux"):
        tool = shutil.which("unshare")
        if tool is not None:
            found = Isolation("unshare", tool)
            if _works(found.wrap([true], ())):
                return found
    return Isolation("none")
