"""Time `docker run` to the first byte of /_proof/healthz and to the host's first /api/session 200."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request


def status(url: str, headers: dict[str, str]) -> int:
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0


def main() -> None:
    url, header, _, *command = sys.argv[1:]
    key, value = header.split("=", 1)
    started = time.monotonic()
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
    found: dict[str, float | None] = {"shim": None, "host": None}
    while time.monotonic() - started < 240 and found["host"] is None:
        if found["shim"] is None and status(f"{url}/_proof/healthz", {}) == 200:
            found["shim"] = round(time.monotonic() - started, 2)
        if (
            found["shim"] is not None
            and status(f"{url}/api/session", {key: value}) == 200
        ):
            found["host"] = round(time.monotonic() - started, 2)
        time.sleep(0.1)
    print(json.dumps(found))


if __name__ == "__main__":
    main()
