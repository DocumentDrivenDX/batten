"""Leftovers from a host that died mid-render: job directories.

It does not signal any process. The browser exits when the host's pipe closes, and a recorded
group id could belong to something else by now."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

PREFIX = "batten-browser-"
LOCK = "job.lock"


def write_lock(directory: Path, group: int) -> None:
    """Record which host process owns this job and which group it runs in."""
    (directory / LOCK).write_text(json.dumps({"host": os.getpid(), "group": group}))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap_stale(root: Path | None = None) -> int:
    """Remove job directories whose host process is gone. Returns how many were removed.
    A directory with no readable lock is left alone."""
    base = root or Path(tempfile.gettempdir())
    count = 0
    for directory in base.glob(PREFIX + "*"):
        try:
            data = json.loads((directory / LOCK).read_text())
            host = int(data["host"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if host == os.getpid() or _alive(host):
            continue
        shutil.rmtree(directory, ignore_errors=True)
        count += 1
    return count
