"""Report the container's platform facts as one JSON object."""

from __future__ import annotations

import importlib
import json
import os
import platform
import subprocess
import sys

MODULES = [
    "umf",
    "umf._rust_core",
    "psycopg",
    "pydantic_core",
    "cryptography",
    "cffi",
    "jiter",
    "regex",
    "tiktoken",
    "wrapt",
    "google.protobuf",
    "psutil",
]


def imports() -> dict[str, str]:
    found: dict[str, str] = {}
    for name in MODULES:
        try:
            module = importlib.import_module(name)
            found[name] = "ok " + str(getattr(module, "__version__", ""))
        except ModuleNotFoundError:
            found[name] = "not installed"
        except Exception as error:
            found[name] = f"failed: {type(error).__name__}: {error}"
    return found


def unshare() -> dict[str, object]:
    done = subprocess.run(
        ["unshare", "--user", "--net", "--pid", "--fork", "--mount-proc", "true"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    plain = subprocess.run(
        ["unshare", "--user", "--net", "true"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    try:
        limit = open("/proc/sys/user/max_user_namespaces").read().strip()
    except OSError as error:
        limit = f"unreadable: {error}"
    return {
        "user_net": {"returncode": plain.returncode, "stderr": plain.stderr.strip()},
        "user_net_pid_mountproc": {
            "returncode": done.returncode,
            "stderr": done.stderr.strip(),
        },
        "max_user_namespaces": limit,
    }


def report() -> dict[str, object]:
    try:
        import psycopg

        libpq = psycopg.pq.version()
        impl = psycopg.pq.__impl__
    except Exception as error:
        libpq, impl = None, f"unavailable: {error}"
    return {
        "python": platform.python_version(),
        "machine": platform.machine(),
        "libc": " ".join(platform.libc_ver()),
        "uid": os.getuid(),
        "libpq": libpq,
        "psycopg_impl": impl,
        "imports": imports(),
        "unshare": unshare(),
    }


if __name__ == "__main__":
    json.dump(report(), sys.stdout)
    print()
