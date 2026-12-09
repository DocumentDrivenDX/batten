"""Find Node and build the hook process's fixed command line.

Every hook process runs with Node's permission model on and read access to its own
directory only (the runner and the admitted module are the only files in it). From Node
25 the permission model also denies the network (`fetch`, `node:net`, `node:dns`, Unix
sockets) unless `--allow-net` is passed, which the host never does. So a hook's only way
out is the capability path, and egress allowlists hold at the process boundary.

Earlier Nodes do not gate the network (Node 22: `fetch` and `node:net` connect), so a hook
there could reach unauthenticated endpoints, such as services on 127.0.0.1, and send what
it read through `storage` or `call.inputs` to any host, around `approved_hosts`. Node
before 25 is therefore refused unless the operator opts in with `allow_ungated_network`,
meant for local development; the opt-in is logged and means egress allowlists are NOT
enforced at the process boundary. Node older than 22.13 (where `--permission` became
stable) is never accepted, and neither is Node 20 (known permission-model bypasses).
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
    def gates_network(self) -> bool:
        """Whether `--permission` denies the network on this Node (25 and later)."""
        return self.version[0] >= 25

    def argv(self, directory: Path) -> list[str]:
        """Arguments fixed by the host; nothing from the release or the call is in them.

        Node reads a comma in `--allow-fs-read` as a separator, so a directory whose path
        has one is refused rather than granted as two paths."""
        if "," in str(directory):
            raise ValueError("hook directory path contains a comma")
        return [
            self.executable,
            "--permission",
            f"--allow-fs-read={directory}",
            str(directory / RUNNER),
        ]


def locate(node: str | None, *, allow_ungated_network: bool = False) -> NodeCommand:
    """The Node to run hooks with: `node` (a path or a name on PATH), else `node` on PATH.

    Needs Node 25 or later, which gates the network. With `allow_ungated_network` Node
    22.13 or later is accepted, with no network containment (see the module note)."""
    found = shutil.which(node or "node")
    if found is None:
        raise ValueError("no Node executable found for TypeScript hooks")
    version = _version(found)
    command = NodeCommand(found, version)
    if command.gates_network:
        return command
    if not allow_ungated_network:
        raise ValueError(
            "TypeScript hooks need Node 25 or later, which denies the network to the "
            "hook; allow_ungated_network=True accepts Node 22.13 or later for local "
            "development, without egress containment"
        )
    if version < (22, 13, 0):
        raise ValueError("TypeScript hooks need Node 22.13 or later")
    return command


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
