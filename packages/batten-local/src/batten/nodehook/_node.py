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
        return self.version[0] >= 25

    def argv(self, directory: Path) -> list[str]:
        if "," in str(directory):
            raise ValueError("hook directory path contains a comma")
        return [
            self.executable,
            "--permission",
            f"--allow-fs-read={directory}",
            str(directory / RUNNER),
        ]


def locate(node: str | None, *, allow_ungated_network: bool = False) -> NodeCommand:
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
