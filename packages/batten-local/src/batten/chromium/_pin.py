"""Binary pinning: a browser runs only if its sha256 matches a recorded pin."""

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
    """A browser file and the sha256 it is expected to have."""

    path: Path
    sha256: str

    def digest(self) -> str:
        """Streamed sha256 of the file as it is now; never cached."""
        hasher = hashlib.sha256()
        with self.path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                hasher.update(chunk)
        return hasher.hexdigest()

    def verify(self) -> str:
        """The digest, or `unavailable` when the file is missing, unpinned or different."""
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
    """The pinned digest for this platform from `pins.json`; a placeholder stays a placeholder."""
    data = json.loads(PINS.read_text())
    entry = data["platforms"].get(key or platform_key(), {})
    return str(entry.get("sha256", "PLACEHOLDER"))


def version_of(path: Path, libraries: str | None = None) -> str:
    """The browser's own `--version` line, shortened to the number. `libraries` is the
    operator's `LD_LIBRARY_PATH`, matching `sandbox_works`'s scrubbed environment: a binary
    that needs supplied libraries cannot even print its version without it."""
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
