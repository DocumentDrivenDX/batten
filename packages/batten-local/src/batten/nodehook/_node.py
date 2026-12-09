"""Find Node and build the hook process's fixed command line.

Every hook process runs with Node's permission model on and read access to its own
directory only (the runner and the admitted module are the only files in it). The flag is
`--permission` from Node 22.13 and 23.5, and `--experimental-permission` before that,
back to Node 20. Node older than 20 has no permission model and is refused.

Checked on Node 22.22.0 (the only version run): file-system writes anywhere, reads
outside the hook's directory, child processes, worker threads and `process.binding` are
denied; native addons and WASI are denied by the model unless granted, which they are not.
Not denied: network access. `fetch` and `node:net` connect, and so would `node:http(s)`,
`node:dns` and `node:dgram`, including through `process.getBuiltinModule`. Node 25 added
`--allow-net`, after which the same flags also deny the network; that has not been run
here. Node 20 is accepted on the strength of its documentation and has not been run. So
on Node 22 a TypeScript hook has the network trust of a Python hook: operator-reviewed
code. It holds no credential, so a credentialed host is reachable only through egress.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from subprocess import SubprocessError, run

RUNNER = "runner.mjs"
MODULE = "hook.mjs"
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)\s*")


@dataclass(frozen=True)
class NodeCommand:
    executable: str
    version: tuple[int, int, int]

    @property
    def stable_permission(self) -> bool:
        major, minor, _ = self.version
        return (
            major >= 24 or (major == 23 and minor >= 5) or (major == 22 and minor >= 13)
        )

    def argv(self, directory: Path) -> list[str]:
        """Arguments fixed by the host; nothing from the release or the call is in them."""
        if self.stable_permission:
            flags = ["--permission", f"--allow-fs-read={directory}"]
        else:
            flags = ["--experimental-permission", f"--allow-fs-read={directory}/*"]
        return [self.executable, *flags, str(directory / RUNNER)]


def locate(node: str | None) -> NodeCommand:
    """The Node to run hooks with: `node` (a path or a name on PATH), else `node` on PATH."""
    found = shutil.which(node or "node")
    if found is None:
        raise ValueError("no Node executable found for TypeScript hooks")
    version = _version(found)
    if version[0] < 20:
        raise ValueError("TypeScript hooks need Node 20 or later")
    return NodeCommand(found, version)


def _version(executable: str) -> tuple[int, int, int]:
    try:
        done = run(
            [executable, "--version"],
            capture_output=True,
            check=True,
            timeout=10,
            env={},
        )
    except (OSError, SubprocessError):
        raise ValueError("Node did not report its version") from None
    match = VERSION.fullmatch(done.stdout.decode(errors="replace"))
    if match is None:
        raise ValueError("Node did not report its version")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch
