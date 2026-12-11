"""Reads packages.ubuntu.com (HTML pages only, no .deb, no Packages index) and writes
`scripts/probes/browser_files.json`: the Ubuntu 22.04 (jammy) amd64 .deb files Chromium may need
in the Apps container that the image does not already install.

    uv run python scripts/browser_debs.py INSTALLED.txt

`INSTALLED.txt` is the `name version` list the App probe reports from /var/lib/dpkg/status
(`browser_probe.py --no-browser`). A package whose name is installed there is taken as present;
version bounds are not checked, so the App verifies each file's soname after unpacking. A
dependency is followed through its first alternative that is not installed. Tier says how sure
the root is: `certain` (the six libraries the arm64 job and the matching x86-64 binary both
name), `likely` (Playwright's Chromium dependency list for Ubuntu 22.04), `uncertain` (linked
by full Chromium, perhaps not by chrome-headless-shell). `ldd` of the extracted binary decides.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SUITES = ("jammy-updates", "jammy")
ROOTS = {
    "certain": [
        "libatk1.0-0",
        "libxcomposite1",
        "libxdamage1",
        "libxfixes3",
        "libxkbcommon0",
        "libatspi2.0-0",
    ],
    "likely": [
        "libnss3",
        "libgbm1",
        "libasound2",
        "libatk-bridge2.0-0",
        "libcups2",
        "libdbus-1-3",
        "libdrm2",
        "libglib2.0-0",
        "libxrandr2",
    ],
    "uncertain": ["libpango-1.0-0", "libcairo2"],
}
RANK = {"certain": 0, "likely": 1, "uncertain": 2}
OUT = Path(__file__).parent / "probes" / "browser_files.json"


CACHE: Path | None = (
    None  # an optional directory so a rerun resumes where a timeout stopped
)


def get(url: str) -> str | None:
    cached = CACHE / hashlib.sha256(url.encode()).hexdigest() if CACHE else None
    if cached and cached.exists():
        return cached.read_text() or None
    page = fetch(url)
    if cached:
        cached.write_text(page or "")
    return page


def fetch(url: str) -> str | None:
    for attempt in range(4):
        time.sleep(0.4)
        try:
            with urllib.request.urlopen(url, timeout=90) as response:
                return response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if error.code < 500 or attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))
        except (TimeoutError, urllib.error.URLError):
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))
    return None


def depends(page: str) -> list[list[str]]:
    """The hard dependencies, each a list of alternatives, from the first `uldep` list."""
    start = page.find('<ul class="uldep">', page.index('id="pdeps"'))
    end = page.find("</ul>", start)
    out = []
    for dt in re.findall(r"<dt>(.*?)</dt>", page[start:end], re.S):
        names = re.findall(r'<a href="/[^/]+/([^"]+)">', dt)
        if names:
            out.append(names)
    return out


def package(name: str) -> dict[str, Any]:
    for suite in SUITES:
        page = get(f"https://packages.ubuntu.com/{suite}/{name}")
        down = get(f"https://packages.ubuntu.com/{suite}/amd64/{name}/download")
        if page is None or down is None:
            continue
        size = re.search(r"Exact Size</th>\s*<td[^>]*>(\d+) Byte", down, re.S)
        sha = re.search(r"SHA256 checksum</th>\s*<td><tt>([0-9a-f]{64})", down, re.S)
        path = re.search(r'href="https?://[^"/]+(?:/[^"/]+)*?/(pool/[^"]+\.deb)"', down)
        if not (size and sha and path):
            continue  # this suite's page says "Not Available": the file is in the other one
        pool = path.group(1)
        return {
            "package": name,
            "suite": suite,
            "filename": pool.rsplit("/", 1)[1],
            "url": f"https://archive.ubuntu.com/ubuntu/{pool}",
            "size": int(size.group(1)),
            "sha256": sha.group(1),
            "depends": depends(page),
        }
    raise RuntimeError(f"{name}: not in {SUITES}")


def main(installed_file: str, cache: str | None = None) -> None:
    global CACHE
    if cache:
        CACHE = Path(cache)
        CACHE.mkdir(parents=True, exist_ok=True)
    installed = {
        line.split()[0] for line in Path(installed_file).read_text().splitlines()
    }
    found: dict[str, dict[str, Any]] = {}
    todo = [(root, tier) for tier, roots in ROOTS.items() for root in roots]
    while todo:
        name, tier = todo.pop(0)
        if name in installed:
            continue
        known = found.get(name)
        if known and RANK[str(known["tier"])] <= RANK[tier]:
            continue
        info = known or package(name)
        info["tier"] = tier
        found[name] = info
        for alternatives in info["depends"]:
            if not any(alt in installed for alt in alternatives):
                todo.append((alternatives[0], tier))
    files = sorted(
        found.values(), key=lambda f: (RANK[str(f["tier"])], str(f["package"]))
    )
    for entry in files:
        entry.pop("depends")
    OUT.write_text(
        json.dumps({"suite": "ubuntu jammy amd64", "files": files}, indent=1) + "\n"
    )
    total = sum(f["size"] for f in files)
    print(f"{len(files)} files, {total:,} bytes -> {OUT}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
