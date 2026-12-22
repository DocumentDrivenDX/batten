"""How a run is confined: `sandbox-exec` on macOS, user, network, pid and mount namespaces
on Linux, or nothing, which admission refuses unless the operator approves it."""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from subprocess import SubprocessError, run

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
DEVICES = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/dtracehelper")
SYSTEM = ("/usr", "/System", "/bin", "/dev", "/private/var/db/timezone")
UNSHARE = (
    "--user",
    "--map-root-user",
    "--net",
    "--pid",
    "--fork",
    "--kill-child",
    "--mount-proc",
)


def _quoted(path: Path | str) -> str:
    text = str(path)
    if '"' in text or "\\" in text:
        raise ValueError("path cannot be quoted in a sandbox profile")
    return f'"{text}"'


def profile(root: Path, writable: tuple[Path, ...]) -> str:
    """Deny every socket; every write except under `writable` and a few devices; reading
    the contents of anything but system directories and the run's `root`; and another
    process's information. It cannot hide another process's start-up arguments and
    environment from `sysctl(KERN_PROCARGS2)` (CONTRACT-040, residual risk)."""
    writes = " ".join(f"(subpath {_quoted(p)})" for p in writable)
    devices = " ".join(f"(literal {_quoted(d)})" for d in DEVICES)
    reads = " ".join(f"(subpath {_quoted(p)})" for p in (*SYSTEM, root))
    return (
        "(version 1)(allow default)(deny network*)"
        f"(deny file-write*)(allow file-write* {writes} {devices})"
        f'(deny file-read-data)(allow file-read-data (literal "/") {reads})'
        "(deny process-info* (target others))"
    )


@dataclass(frozen=True)
class Isolation:
    """`kind` is `sandbox-exec`, `unshare` or `none`; `tool` is the wrapper's path."""

    kind: str
    tool: str = ""

    @property
    def network_denied(self) -> bool:
        return self.kind != "none"

    def wrap(
        self, argv: list[str], root: Path, writable: tuple[Path, ...]
    ) -> list[str]:
        if self.kind == "sandbox-exec":
            return [self.tool, "-p", profile(root, writable), *argv]
        if self.kind == "unshare":
            return [self.tool, *UNSHARE, "--", *argv]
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
        scratch = Path("/private/tmp")
        if _works(found.wrap([true], scratch, (scratch,))):
            return found
    if sys.platform.startswith("linux"):
        tool = shutil.which("unshare")
        if tool is not None:
            found = Isolation("unshare", tool)
            if _works(found.wrap([true], Path("/"), ())):
                return found
    return Isolation("none")
