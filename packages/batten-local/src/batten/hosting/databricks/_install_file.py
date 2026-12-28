from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

MARKERS = {
    "linux-x86_64": "sys_platform == 'linux' and platform_machine == 'x86_64'",
    "linux-aarch64": "sys_platform == 'linux' and platform_machine == 'aarch64'",
    "darwin-arm64": "sys_platform == 'darwin' and platform_machine == 'arm64'",
}


def marker(lock: dict[str, Any], entry: dict[str, Any]) -> str:
    if len(entry["targets"]) == len(lock["targets"]):
        return ""
    found = sorted({MARKERS[where.rsplit("-py", 1)[0]] for where in entry["targets"]})
    return " ; " + " or ".join(f"({item})" for item in found)


def install_file(
    lock: dict[str, Any],
    wheels: Path | None = None,
    published: Sequence[str] = (),
    *,
    application: bool = True,
) -> str:
    """`wheels` are installed from files; `published` are lines for wheels on PyPI.
    A profile without an application takes only Batten's own wheels from `wheels`."""
    lines = ["--only-binary :all:", "--require-hashes"]
    own = {name.replace("-", "_") for name in lock["own"]}
    for path in sorted(wheels.glob("*.whl")) if wheels else ():
        if not application and path.name.split("-")[0] not in own:
            continue
        lines.append(
            f"./wheels/{path.name} --hash=sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
        )
    lines.extend(published)
    for entry in lock["distributions"]:
        hashes = "".join(f" \\\n    --hash={item}" for item in entry["hashes"])
        lines.append(
            f"{entry['name']}=={entry['version']}{marker(lock, entry)}{hashes}"
        )
    return "\n".join(lines) + "\n"
