"""The watchdog: memory, process count and disk for one job's process tree, polled."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

INTERVAL = 0.1


@dataclass(frozen=True)
class Snapshot:
    rss_bytes: int = 0
    processes: int = 0
    disk_bytes: int = 0


Runner = Callable[[], str]


def _ps() -> str:
    """Every process: pid, parent, group, resident kilobytes. Works the same on macOS and
    Linux, with no `/proc`."""
    return subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,pgid=,rss="],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    ).stdout


def _rows(text: str) -> list[tuple[int, int, int, int]]:
    rows = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])))
    return rows


def sample_tree(group: int, runner: Runner = _ps) -> tuple[int, int]:
    """(resident bytes, process count) of the group and every descendant of its leader, so a
    process that left the group is still counted."""
    rows = _rows(runner())
    members = {pid for pid, _, pgid, _ in rows if pgid == group or pid == group}
    grew = True
    while grew:
        grew = False
        for pid, ppid, _, _ in rows:
            if ppid in members and pid not in members:
                members.add(pid)
                grew = True
    chosen = [r for r in rows if r[0] in members]
    return sum(r[3] for r in chosen) * 1024, len(chosen)


def directory_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size
    return total


def kill_group(group: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal.SIGKILL)


class Watchdog:
    """Kills the group the first time any ceiling is exceeded and records which."""

    def __init__(
        self,
        group: int,
        profile: Path,
        memory_bytes: int,
        processes: int,
        disk_bytes: int,
        runner: Runner = _ps,
        interval: float = INTERVAL,
    ) -> None:
        self._group, self._profile = group, profile
        self._limits = (memory_bytes, processes, disk_bytes)
        self._runner, self._interval = runner, interval
        self.tripped: str | None = None

    def check(self) -> Snapshot:
        rss, count = sample_tree(self._group, self._runner)
        disk = directory_bytes(self._profile)
        memory, processes, limit = self._limits
        for name, value, ceiling in (
            ("memory", rss, memory),
            ("processes", count, processes),
            ("disk", disk, limit),
        ):
            if value > ceiling and self.tripped is None:
                self.tripped = name
                kill_group(self._group)
        return Snapshot(rss, count, disk)

    async def run(self) -> None:
        while self.tripped is None:
            await asyncio.sleep(self._interval)
            await asyncio.to_thread(self.check)
