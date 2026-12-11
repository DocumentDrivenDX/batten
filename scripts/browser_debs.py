"""Reads package metadata (no .deb, no Packages index) and writes `scripts/probes/browser_files.json`:
the Ubuntu 22.04 (jammy) amd64 .deb files `chrome-headless-shell-linux64` needs in the Apps
container that the image does not already install.

    uv run python scripts/browser_debs.py INSTALLED.txt [CACHE_DIR]

`INSTALLED.txt` is the `name version` list the App probe reports from /var/lib/dpkg/status
(`browser_probe.py --no-browser`). The roots are the packages of the libraries the real binary's
`ldd` reported missing in the App (2026-12-10 run); dependencies come from packages.ubuntu.com
(the first real list, built from a guess, followed none because of a parsing bug and named three
files the binary never loads). Filename, size and sha256 come from Launchpad's publishing record
of the newest published version, which is what the archive pool holds (older versions are
deleted, so a list goes stale); each URL answers a HEAD request. A package whose name is
installed is taken as present; version bounds are not checked.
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
    "needed": [
        "libatk1.0-0",
        "libatk-bridge2.0-0",
        "libatspi2.0-0",
        "libasound2",
        "libdbus-1-3",
        "libdrm2",
        "libgbm1",
        "libglib2.0-0",
        "libnspr4",
        "libnss3",
        "libwayland-server0",
        "libxcb-randr0",
        "libxcomposite1",
        "libxdamage1",
        "libxfixes3",
        "libxi6",
        "libxkbcommon0",
        "libxrandr2",
        "libxrender1",
    ],
}
RANK = {"needed": 0}
# Data-only dependencies (alsa and atk data, drm ids, keyboard layouts): no `ldd` line names
# them, and the conformance catalogue qualified in the App without them (2026-12-10).
SKIP = {"libasound2-data", "libatk1.0-data", "libdrm-common", "xkb-data"}
LAUNCHPAD = "https://api.launchpad.net/devel/ubuntu/+archive/primary"
SERIES = "https://api.launchpad.net/devel/ubuntu/jammy/amd64"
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
    if "Other Packages Related" not in page:
        return []  # no dependencies at all
    start = page.find('<ul class="uldep">', page.index("Other Packages Related"))
    start = page.find('<ul class="uldep">', page.index("</table>", start))
    end = page.find("</ul>", start)
    out = []
    for dt in re.findall(r"<dt>(.*?)</dt>", page[start:end], re.S):
        names = re.findall(r'<a href="/[^/]+/([^"]+)">', dt)
        if names:
            out.append(names)
    return out


def newest(name: str) -> dict[str, Any]:
    """Launchpad's record of the newest published jammy amd64 build: filename, size, sha256."""
    query = (
        f"{LAUNCHPAD}?ws.op=getPublishedBinaries&binary_name={name}&exact_match=true"
        f"&distro_arch_series={SERIES}&status=Published"
    )
    entries = json.loads(get(query) or "{}").get("entries", [])
    if not entries:
        raise RuntimeError(f"{name}: no published jammy amd64 build")
    best = max(entries, key=lambda e: e["date_published"])
    (meta,) = json.loads(
        get(best["self_link"] + "?ws.op=binaryFileUrls&include_meta=true") or "[]"
    )
    filename = meta["url"].rsplit("/", 1)[1]
    source = best["source_package_name"]
    prefix = source[:4] if source.startswith("lib") else source[0]
    pool = f"pool/{best['component_name']}/{prefix}/{source}/{filename}"
    return {
        "package": name,
        "pocket": best["pocket"],
        "filename": filename,
        "url": f"https://archive.ubuntu.com/ubuntu/{pool}",
        "size": meta["size"],
        "sha256": meta["sha256"],
    }


def package(name: str) -> dict[str, Any]:
    info = newest(name)
    for suite in SUITES:
        page = get(f"https://packages.ubuntu.com/{suite}/{name}")
        if page and "<h1>Package:" in page:
            info["depends"] = depends(page)
            return info
    raise RuntimeError(f"{name}: no packages.ubuntu.com page in {SUITES}")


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
        if name in installed or name in SKIP:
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
