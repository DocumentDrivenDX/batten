from __future__ import annotations

import hashlib
import json
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from batten.browser import BrowserError

PINS = Path(__file__).with_name("pins.json")
DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class BinaryPin:
    path: Path
    sha256: str

    def digest(self) -> str:
        hasher = hashlib.sha256()
        with self.path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                hasher.update(chunk)
        return hasher.hexdigest()

    def verify(self) -> str:
        if not DIGEST.fullmatch(self.sha256):
            raise BrowserError("unavailable", "browser binary is not pinned")
        try:
            found = self.digest()
        except OSError:
            raise BrowserError("unavailable", "browser binary missing") from None
        if found != self.sha256:
            raise BrowserError("unavailable", "browser binary does not match its pin")
        return found


def platform_key() -> str:
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        return "mac-arm64" if machine in {"arm64", "aarch64"} else "mac-x64"
    return "linux-arm64" if machine in {"arm64", "aarch64"} else "linux64"


def recorded_digest(key: str | None = None) -> str:
    data = json.loads(PINS.read_text())
    entry = data["platforms"].get(key or platform_key(), {})
    return str(entry.get("sha256", "PLACEHOLDER"))


def version_of(path: Path, libraries: str | None = None) -> str:
    out = subprocess.run(
        [str(path), "--version"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        env={"LANG": "C", **({"LD_LIBRARY_PATH": libraries} if libraries else {})},
    ).stdout
    found = re.search(r"\d+(?:\.\d+){2,3}", out)
    return found.group(0) if found else "unknown"
