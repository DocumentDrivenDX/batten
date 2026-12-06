"""Run as `python -I _launch.py ...`: place the DevTools pipe on fds 3 and 4, set the kernel
backstops and exec the browser with exactly the environment passed as JSON in argv.

Imports nothing from batten, so it runs under `-I` with no path. `RLIMIT_AS` and `RLIMIT_NPROC`
are deliberately not set: Chromium reserves huge address ranges, and the process-count limit
is per OS user, not per job. Memory and process count belong to the watchdog."""

from __future__ import annotations

import fcntl
import json
import os
import resource
import sys


def _move_above(fd: int, floor: int) -> int:
    return fcntl.fcntl(fd, fcntl.F_DUPFD, floor)


def main(argv: list[str]) -> None:
    read_fd, write_fd, cpu_seconds, file_bytes = (int(x) for x in argv[:4])
    environment = json.loads(argv[4])
    command = argv[6:] if argv[5] == "--" else []
    if not command:
        os._exit(64)
    source, sink = _move_above(read_fd, 10), _move_above(write_fd, 11)
    os.dup2(source, 3)
    os.dup2(sink, 4)
    for fd in range(5, 256):
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        # If the machine runs out of memory, the browser dies before the host does.
        with open("/proc/self/oom_score_adj", "w") as handle:
            handle.write("1000")
    except OSError:
        pass
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (file_bytes, file_bytes))
    os.execve(command[0], command, environment)


if __name__ == "__main__":
    main(sys.argv[1:])
