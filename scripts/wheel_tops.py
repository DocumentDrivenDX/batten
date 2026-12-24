"""The top-level names each locked wheel installs, read from PyPI (ADR-024).

Only the zip's central directory is fetched, with HTTP range requests, so a lock is
annotated without downloading its wheels.
"""

from __future__ import annotations

import io
import json
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from typing import Any

INDEX = "https://pypi.org/pypi"
Lister = Callable[[str, str, list[str]], list[list[str]]]


class Remote(io.RawIOBase):
    def __init__(self, url: str) -> None:
        self.url, self.position = url, 0
        head = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(head) as response:
            self.size = int(response.headers["Content-Length"])

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = 0) -> int:
        start = {0: 0, 1: self.position, 2: self.size}[whence]
        self.position = start + offset
        return self.position

    def readinto(self, buffer: Any) -> int:
        if self.position >= self.size:
            return 0
        end = min(self.position + len(buffer), self.size) - 1
        ranged = urllib.request.Request(
            self.url, headers={"Range": f"bytes={self.position}-{end}"}
        )
        with urllib.request.urlopen(ranged) as response:
            data = response.read()
        buffer[: len(data)] = data
        self.position += len(data)
        return len(data)


def top_level(names: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for name in names:
        first, _, rest = name.partition("/")
        if first.endswith(".dist-info"):
            continue
        if first.endswith(".data"):
            kind, _, inner = rest.partition("/")
            found.add(
                inner.split("/")[0] if kind in {"purelib", "platlib"} else f"<{kind}>"
            )
        else:
            found.add(first)
    return found


def from_pypi(name: str, version: str, hashes: list[str]) -> list[list[str]]:
    with urllib.request.urlopen(f"{INDEX}/{name}/{version}/json") as response:
        files = json.load(response)["urls"]
    urls = {
        f"sha256:{item['digests']['sha256']}": item["url"]
        for item in files
        if item["filename"].endswith(".whl")
    }
    return [
        zipfile.ZipFile(io.BufferedReader(Remote(urls[digest]), 65536)).namelist()
        for digest in hashes
        if digest in urls
    ]


def annotate(
    lock: dict[str, Any], own: Iterable[str], lister: Lister = from_pypi
) -> None:
    for entry in lock["distributions"]:
        if entry["name"] in own:
            continue
        wheels = lister(entry["name"], entry["version"], entry["hashes"])
        if not wheels:
            raise SystemExit(f"no locked wheel of {entry['name']} {entry['version']}")
        entry["top"] = sorted(set().union(*(top_level(names) for names in wheels)))
