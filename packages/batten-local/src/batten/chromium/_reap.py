from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

PREFIX = "batten-browser-"
LOCK = "job.lock"


def write_lock(directory: Path, group: int) -> None:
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
