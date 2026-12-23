from __future__ import annotations

import ctypes
import sys

PR_SET_DUMPABLE = 4


def harden_host() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    libc = ctypes.CDLL(None, use_errno=True)
    return libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
