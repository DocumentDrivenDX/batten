"""Keep the host's own environment out of a same-user child's reach."""

from __future__ import annotations

import ctypes
import sys

PR_SET_DUMPABLE = 4


def harden_host() -> bool:
    """Linux: `prctl(PR_SET_DUMPABLE, 0)` makes `/proc/<host pid>/environ` and `mem` unreadable
    to other processes of the same user, which scrubbing the child's environment alone does not.
    Returns True when it took effect. macOS has no `/proc`, but a same-user process can still
    read another process's environment there and this call does not change that; an operator who
    needs it closed runs the browser as another user. Windows is unsupported."""
    if not sys.platform.startswith("linux"):
        return False
    libc = ctypes.CDLL(None, use_errno=True)
    return libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
