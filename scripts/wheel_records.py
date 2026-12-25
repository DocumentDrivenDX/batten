"""The digest of each locked wheel's files, read from its RECORD on PyPI (ADR-024).

Only the zip's central directory and the RECORD member are fetched, with HTTP range
requests, so a lock is annotated without downloading its wheels.
"""

from __future__ import annotations

import email.parser
import hashlib
import importlib.metadata
import io
import json
import re
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from typing import Any

INDEX = "https://pypi.org/pypi"
Lister = Callable[[str, str, list[str]], list[str]]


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


def record_digest(record: str) -> str:
    from batten.hosting.databricks._lock import manifest

    entries = []
    for line in record.splitlines():
        if not line.strip():
            continue
        path, digest, _ = line.rsplit(",", 2)
        if ".data/" in path.split("/", 1)[0] + "/":
            raise SystemExit(
                f"a locked wheel installs {path} from .data, which is not supported"
            )
        entries.append((path, digest))
    return manifest(entries)


def read_record(url: str) -> str:
    archive = zipfile.ZipFile(io.BufferedReader(Remote(url), 65536))
    [record] = [
        n
        for n in archive.namelist()
        if n.count("/") == 1 and n.endswith(".dist-info/RECORD")
    ]
    return archive.read(record).decode()


def from_pypi(name: str, version: str, hashes: list[str]) -> list[str]:
    with urllib.request.urlopen(f"{INDEX}/{name}/{version}/json") as response:
        files = json.load(response)["urls"]
    urls = {
        f"sha256:{item['digests']['sha256']}": item["url"]
        for item in files
        if item["filename"].endswith(".whl")
    }
    published = {f"sha256:{item['digests']['sha256']}" for item in files}
    if unknown := sorted(set(hashes) - published):
        raise SystemExit(f"{name} {version}: locked hashes not on PyPI: {unknown}")
    return [read_record(urls[digest]) for digest in hashes if digest in urls]


def published_wheels(names: Iterable[str]) -> list[str]:
    """Batten's own wheels on PyPI at the version of the running `batten-local`."""
    version = importlib.metadata.version("novirhyza-batten-local")
    lines = []
    for name in sorted(names):
        try:
            with urllib.request.urlopen(f"{INDEX}/{name}/{version}/json") as response:
                files = json.load(response)["urls"]
        except urllib.error.HTTPError as error:
            raise SystemExit(
                f"{name} {version} is not on PyPI; pass the wheels instead"
            ) from error
        [digest] = [
            item["digests"]["sha256"]
            for item in files
            if item["filename"].endswith("-py3-none-any.whl")
        ]
        lines.append(f"{name}=={version} --hash=sha256:{digest}")
    return lines


def released_entry(
    lock: dict[str, Any], name: str, version: str, url: str, sha256: str
) -> dict[str, Any]:
    """A wheel published only as a release asset, locked on every target by the hash
    its release lists. Its dependencies must already be in the lock."""
    with urllib.request.urlopen(url) as response:
        raw = response.read()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise SystemExit(f"{name} {version}: {url} does not have the locked hash")
    archive = zipfile.ZipFile(io.BytesIO(raw))
    info = f"{name.replace('-', '_')}-{version}.dist-info"
    metadata = email.parser.Parser().parsestr(archive.read(f"{info}/METADATA").decode())
    locked = {entry["name"] for entry in lock["distributions"]}
    needed = {
        re.sub(r"[-_.]+", "-", re.split(r"[\s\[<>=!~;(]", item, maxsplit=1)[0]).lower()
        for item in metadata.get_all("Requires-Dist") or ()
        if "extra ==" not in item
    }
    if missing := sorted(needed - locked):
        raise SystemExit(
            f"{name} {version} needs {missing}, which the lock does not hold"
        )
    return {
        "name": name,
        "version": version,
        "targets": list(lock["targets"]),
        "hashes": [f"sha256:{sha256}"],
        "records": [record_digest(archive.read(f"{info}/RECORD").decode())],
    }


def annotate(
    lock: dict[str, Any], own: Iterable[str], lister: Lister = from_pypi
) -> None:
    for entry in lock["distributions"]:
        if entry["name"] in own:
            continue
        records = lister(entry["name"], entry["version"], entry["hashes"])
        if not records:
            raise SystemExit(f"no locked wheel of {entry['name']} {entry['version']}")
        entry["records"] = sorted({record_digest(record) for record in records})
